"""#2284: the lane gate and the bottleneck read each case file, stored metric and queued row once, with the same output."""
import json
import math
import shutil

import pytest
import yaml

from evals import core
from harness import ds4, fetching, holdout, power, reply_cap, screen, store, yield_stop


def _case(root, cid, modality="svg", **extra):
    (root / f"{cid}.yaml").write_text(yaml.safe_dump({
        "id": cid, "modality": modality, "prompt": "say hi", "methods": ["llm"],
        "assert": {"min_shapes": 1}, **extra}), encoding="utf-8")


@pytest.fixture
def root(tmp_path):
    out = tmp_path / "cases"
    out.mkdir()
    for i in range(8):
        _case(out, f"c{i}")
    holdout._cases.cache_clear()
    holdout._splits.cache_clear()
    return out


def _count(monkeypatch, owner, name):
    calls = []
    real = getattr(owner, name)
    monkeypatch.setattr(owner, name, lambda *a, **k: calls.append(a) or real(*a, **k))
    return calls


def test_the_splits_and_the_screen_load_the_shipped_cases_once(root, monkeypatch):
    loads = _count(monkeypatch, core, "load_case")
    holdout.splits(root)
    got = screen._cases(str(root))
    assert len(loads) == 8 and [c.id for c in got] == [f"c{i}" for i in range(8)]
    assert got is holdout.shared_cases(root)


def test_load_cases_given_a_listing_walks_nothing_and_loads_the_same(root, monkeypatch):
    listing = tuple(core.files(root))
    walks = _count(monkeypatch, core, "files")
    given = core.load_cases(root, listed=listing)
    assert not walks and given == core.load_cases(root) and len(walks) == 1


def test_a_case_parse_takes_its_stat_from_the_listing(root, monkeypatch):
    listing = tuple(core.files(root))
    core._PARSED.clear()
    core.load_cases(root, listed=listing)
    stats = _count(monkeypatch, type(root), "stat")
    core.load_cases(root, listed=listing)
    assert not [s for s in stats if str(s[0]).endswith(".yaml")]


def test_a_code_cases_preamble_is_read_once_per_stamp(root, monkeypatch):
    (root / "preamble.py").write_text("import os\n", encoding="utf-8")
    for i in range(3):
        (root / f"k{i}.yaml").write_text(yaml.safe_dump({
            "id": f"k{i}", "modality": "code", "prompt": "p", "assert": {"checks": ["assert True"]}}), encoding="utf-8")
    core._PREAMBLES.clear()
    reads = _count(monkeypatch, type(root), "read_text")
    got = [c.preamble for c in core.load_cases(root) if c.modality == "code"]
    assert got == ["import os\n"] * 3
    assert len([r for r in reads if str(r[0]).endswith("preamble.py")]) == 1
    (root / "preamble.py").write_text("import sys\n# edited\n", encoding="utf-8")
    assert {c.preamble for c in core.load_cases(root) if c.modality == "code"} == {"import sys\n# edited\n"}


def test_an_agent_bundle_listing_comes_from_the_case_listing_and_equals_a_walk(tmp_path, monkeypatch):
    case = next(c for c in core.load_cases(core.SHIPPED / "agent") if c.params.get("repo_digest"))
    copy = tmp_path / "agent"
    shutil.copytree(core.Path(case.source).parent / str(case.params["repo"]), copy / str(case.params["repo"]))
    shutil.copyfile(case.source, copy / core.Path(case.source).name)
    listing = tuple(core.files(copy))
    core._BUNDLE_DIGESTS.clear()
    walked = _count(monkeypatch, core, "files")
    got = core.load_cases(copy, listed=listing)
    assert not [w for w in walked if str(w[0]).endswith("/repo")]
    assert got[0].params["repo_digest"] == case.params["repo_digest"]
    held = core._known
    held.stats = {p: (m, s) for p, m, s in listing}
    held.paths = (sorted(held.stats), held.stats)
    try:
        bundle = copy / str(case.params["repo"]) / "repo"
        assert core._files_under(bundle) == core.files(bundle)
        assert core._files_under(bundle) == [f for f in listing if f[0].startswith(str(bundle) + "/")]
        assert core._files_under(copy / "nowhere") == []
        dotted = str(bundle) + "/../repo"
        assert core._files_under(dotted) == core.files(dotted) and core._files_under(dotted)[0][0].startswith(dotted)
    finally:
        held.stats = held.paths = None


def test_a_new_process_lists_the_case_tree_from_the_index_without_scanning(root, monkeypatch):
    first = holdout._stamp(root)
    core._LISTED.clear()
    core._LISTING_SEEDED.clear()
    scans = core._SCANS[0]
    assert holdout._stamp(root) == first and core._SCANS[0] == scans
    (root / "extra").mkdir()
    _case(root / "extra", "z")
    again = holdout._stamp(root)
    assert any(p.endswith("z.yaml") for p, _, _ in again) and core._SCANS[0] > scans


def test_the_pad_scan_takes_the_listing_a_pinned_block_holds(root, monkeypatch):
    (root / "pad.yaml").write_text("id: p\npad_tokens: 5000\n", encoding="utf-8")
    stamp = holdout._stamp(root)
    walks = _count(monkeypatch, core, "files")
    holdout._pin.roots = ((str(root), False, stamp),)
    try:
        assert ds4.prompt_room(root) == 5000 + ds4.STEP_ROOM
    finally:
        holdout._pin.roots = None
    assert not walks


def test_a_json_text_is_parsed_once_inside_parsed_and_each_time_outside(monkeypatch):
    seen = []
    real = json.loads
    monkeypatch.setattr(yield_stop.json, "loads", lambda text: seen.append(text) or real(text))
    row = {"metrics": '{"completion_tokens": 7}', "attempts": "[]", "failure_class": "", "hit_limit": ""}
    with yield_stop.parsed():
        assert [yield_stop.tokens_of(row) for _ in range(3)] == [7, 7, 7]
        with yield_stop.parsed():
            assert yield_stop.tokens_of(row) == 7
    assert len(seen) == 1
    assert yield_stop.tokens_of(row) == 7 and len(seen) == 2
    with pytest.raises(ValueError):
        yield_stop.loads("{nope")


def _runs(n=3, per=40):
    out = []
    for i in range(n):
        rows = [{"run_id": i, "spec": "m", "case_id": f"c{j}", "repeat_index": 0, "passed": j % 3 != 0,
                 "seconds": 1.0 + j, "failure_class": "", "hit_limit": "", "attempts": "[]",
                 "metrics": json.dumps({"completion_tokens": 100 + 37 * j})} for j in range(per)]
        out.append({"run_id": i, "spec": "m", "base": "m", "budget": 4096, "ladder": (), "top": 4096, "setting": "s", "rows": rows})
    return out


def test_by_tokens_counts_each_row_once_and_keeps_its_answer(monkeypatch):
    runs = _runs()
    monkeypatch.setattr(reply_cap.completion, "budget", lambda lane: 4096)
    rows = [row for r in runs for row in r["rows"]]
    counted = _count(monkeypatch, yield_stop, "tokens_of")
    got = reply_cap.by_tokens(runs, "code")
    assert len(counted) == len(rows)
    tokens = sorted(yield_stop.tokens_of(r) for r in rows if r["passed"])
    cap = reply_cap.stepped(tokens[max(0, math.ceil(reply_cap.QUANTILE * len(tokens)) - 1)] * (1 + reply_cap.MARGIN), 4096)
    assert got["cap"] == cap and got["saved_share"] == yield_stop.rescore(rows, cap if cap < 4096 else None)["saved_share"]


def test_rescore_without_copies_or_with_counts_reports_the_same_totals():
    rows = [r for run in _runs() for r in run["rows"]]
    full = yield_stop.rescore(rows, 250)
    lean = yield_stop.rescore(rows, 250, [yield_stop.tokens_of(r) for r in rows], keep_rows=False)
    assert lean["rows"] == [] and len(full["rows"]) == len(rows)
    assert {k: v for k, v in lean.items() if k != "rows"} == {k: v for k, v in full.items() if k != "rows"}
    assert full["stopped"] and rows[0]["passed"] is False and full["rows"][0] is not rows[0]


@pytest.mark.parametrize("lane,scored", [("code", False), ("code", True), ("svg", False), ("decide", True), ("", False)])
def test_a_lane_drawer_draws_what_the_row_draw_did(lane, scored):
    from harness import continuous, winners
    metrics = [None, "{}", '{"error_rate": 0.25}', '{"error_rate": 3}', "not json"]
    metrics += [json.dumps({m: v}) for m in {*winners.PRIMARY.values(), continuous.metric_of(lane) or "x"} for v in (0.0, 1.0, 0.5)]
    rows = [{"metrics": m, "passed": p} for m in metrics for p in (0, 1)]
    metric = continuous.metric_of(lane) if scored else ""
    name = winners.PRIMARY.get(lane, "")
    from evals.core import direction_of

    def reference(row):
        if scored and metric:
            got = power._row_metric(row, metric)
            return continuous.SCORE_CAP if got is None else min(continuous.SCORE_CAP, max(0.0, got))
        value = power._row_metric(row, name) if name else None
        if value is None:
            return int(bool(row["passed"]))
        return int(value >= 1.0 if direction_of(name) == "higher" else value <= 0.0)
    assert [power.drawer(lane, scored)(r) for r in rows] == [reference(r) for r in rows] == [power.draw(r, lane, scored) for r in rows]


def test_draws_from_looks_a_lane_up_once_not_per_row(monkeypatch):
    from harness import continuous
    asked = _count(monkeypatch, continuous, "metric_of")
    power.draws_from([{"candidate": "k", "case_id": f"c{i}", "metrics": "{}", "passed": 1, "seconds": 1.0} for i in range(50)], "k", "code", True)
    assert len(asked) <= 2


def test_the_power_sum_is_the_one_the_term_by_term_formula_gave():
    def tail(d, need, r):
        return sum(power._pmf(d, j, r) for j in range(need, d + 1))

    def cells(gain, lose, n, alpha):
        disc = gain + lose
        r, sd = gain / disc, math.sqrt(n * disc * (1.0 - disc))
        lo, hi = max(1, math.floor(n * disc - 12.0 * sd) - 1), min(n, math.ceil(n * disc + 12.0 * sd) + 1)
        total = 0.0
        for d in range(lo, hi + 1):
            need = power._critical(d, alpha)
            if need <= d:
                total += power._pmf(n, d, disc) * tail(d, need, r)
        return min(1.0, total)
    for gain, lose, n in [(0.1, 0.02, 40), (0.2, 0.05, 120), (0.05, 0.05, 300), (0.3, 0.1, 17), (0.5, 0.5, 30), (0.9, 0.1, 25)]:
        power.power_cells.cache_clear()
        power._tail.cache_clear()
        assert power.power_cells(gain, lose, n, 0.05) == cells(gain, lose, n, 0.05)
        assert power._tail(10, 7, 0.4) == tail(10, 7, 0.4)


def test_a_store_statement_is_translated_once():
    sql = "SELECT a FROM t WHERE b = ? AND c LIKE 'x%'"
    store.translate.cache_clear()
    assert store.translate(sql) == store.translate(sql) and store.translate.cache_info().hits == 1


class Canned(store.PostgresConnection):
    ROWS = [{"name": "a", "resolved": "a-r", "kind": "weights", "lane": "text", "registry": "", "attaches_to": "",
             "runtime_needed": "", "model_type": "", "library": "", "card_tags": "", "outcome": "queued", "tier": "screen",
             "detail": "", "until": "", "size_bytes": 1, "last_fetch_at": None, "last_fetch_state": None, "inspected": 0, "score": 0},
            {"name": "b", "resolved": None, "kind": "weights", "lane": "text", "registry": "", "attaches_to": "",
             "runtime_needed": "", "model_type": "", "library": "", "card_tags": "", "outcome": "queued", "tier": "screen",
             "detail": "", "until": "", "size_bytes": 2, "last_fetch_at": None, "last_fetch_state": None, "inspected": 0, "score": 0}]

    def __init__(self):
        super().__init__(object())
        self.sent = []

    def _execute(self, sql, params=()):
        self.sent.append(params)
        rows = [store.Row(tuple(r), {k.lower(): i for i, k in enumerate(r)}, r.values()) for r in self.ROWS
                if ":name" not in sql and "%(name)s" not in sql or params["name"] in (r["name"], r["resolved"])]
        return store.Replay(rows, len(rows))


def test_a_queued_row_asked_by_name_comes_from_one_wide_read_inside_a_status_build(monkeypatch):
    monkeypatch.setattr(fetching, "have", lambda *a, **k: False)
    alone = Canned()
    want = {n: fetching.queued(alone, name=n) for n in ("a", "a-r", "b", "none")}
    inside = Canned()
    with store.reads_remembered():
        got = {n: fetching.queued(inside, name=n) for n in ("a", "a-r", "b", "none")}
    assert got == want and [len(v) for v in got.values()] == [1, 1, 1, 0]
    assert len(alone.sent) == 4 and len(inside.sent) == 1


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/file_index.py:prune_parts:except")
def test_pruning_parts_of_an_unreadable_index_directory_drops_nothing_and_says_nothing(tmp_path, monkeypatch):
    from harness import file_index
    monkeypatch.setattr(file_index, "file_for", lambda name: tmp_path / "gone" / "x.pickle")
    assert file_index.prune_parts("none", 0) is None
    (tmp_path / "gone").mkdir()
    old = tmp_path / "gone" / "old.pickle"
    old.write_bytes(b"x")
    file_index.prune_parts("none", -1)
    assert not old.exists()
