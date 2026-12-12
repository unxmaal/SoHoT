"""Decide cases built from knowledge-base entries and routine logs: scrubbed, labelled, split by date. #2434."""
import random
import sqlite3
from pathlib import Path

import pytest
import yaml

from evals import core, decide_ops, redact

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "evals" / "ops_cases"
KNOWN = redact.Known(accounts=("zedquux",), hosts=("quasarbox",))
HOME, VOL, LAN = "/Us" + "ers/zedquux", "/Vol" + "umes/Models", "10.7." + "7.7"
PLANT = f"planted: zedquux ran {HOME}/projects/x on quasarbox (quasarbox.lo" + f"cal, {LAN}) from {VOL}/zedquux/cache"
LEAKED = ("zedquux", "quasarbox", LAN, VOL, "/Us" + "ers/")
WANT = {"owner_decision": 3, "error_rule_fix": 3, "negative_entry": 2, "routine_ok": 3, "routine_flag": 2}


def _entry(kind, i, head, date, **fields):
    lines = [f"#{i} [{kind}] {head}", f"  hash=abc | updated={date} 10:00:00.000000+00:00"]
    lines += [f"  {k}: {v}" for k, v in fields.items()]
    return "\n".join(lines)


def _kb(plant=PLANT):
    out = []
    for n in range(4):
        out.append(_entry("knowledge", 100 + n, f"sohot-topic-{n}", f"2026-10-0{n + 1}",
                          summary=f"Owner chose option {n} for the sohot queue and nothing else, {plant}",
                          detail=f"Scenario {n}: the sohot queue stalled. {plant}", tags="sohot,owner-decision"))
    for n in range(4):
        words = " ".join(f"module_{n}_{k}.helper_{n}_{k}" for k in range(6))
        out.append(_entry("error", 200 + n, f"sohot #{50 + n} failure {words}", f"2026-10-1{n}", context=f"ran in {plant}"))
        out.append(_entry("rule", 300 + n, f"sohot #{50 + n}: lesson number {n} about {words}", f"2026-10-2{n}",
                          content=f"FIXED 2026-10-2{n}, sohot #{50 + n}. {words} {plant}"))
    for n in range(3):
        out.append(_entry("negative", 400 + n, f"deployment {n} sohot", f"2026-10-3{n}",
                          what_failed=f"Ran the thing wrongly {n}. {plant}", correct_approach=f"Run it rightly {n}. {plant}"))
    return "\n".join(out)


def _db(plant=PLANT):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE lane_probes (id INTEGER, at REAL, lane TEXT, spec TEXT, outcome TEXT, reason TEXT,"
                 " http_status INTEGER, error TEXT, seconds REAL, machine_id INTEGER)")
    conn.execute("CREATE TABLE jobs (id INTEGER, title TEXT, kind TEXT, state TEXT, rc INTEGER, note TEXT,"
                 " output TEXT, started_at REAL, finished_at REAL, machine_id INTEGER)")
    base = 1_790_000_000
    for n in range(6):
        conn.execute("INSERT INTO lane_probes VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (n, base + n * 90000, f"lane{n}", f"spec{n}", "up" if n % 3 else "down", plant, 200, plant, 1.5, n % 2))
        conn.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (n, f"job{n} {plant}", "command", "done" if n % 2 else "failed", 0, plant, plant,
                      base + n * 90000, base + n * 90000 + 60, n % 2))
    return conn


def _build(**kw):
    return decide_ops.build(kw.get("kb", _kb()), kw.get("conn", _db()), KNOWN, WANT)


def test_a_planted_path_hostname_and_username_never_reach_a_case():
    cases, dropped = _build()
    assert {c["label_source"] for c in cases} == set(WANT), "scrubbing, not dropping, must keep every source"
    assert dropped == {}
    for c in cases:
        text = decide_ops.case_yaml(c)
        for needle in LEAKED:
            assert needle not in text, (c["id"], needle)


def test_a_case_that_still_leaks_after_scrubbing_is_dropped_not_written(monkeypatch):
    monkeypatch.setattr(decide_ops, "scrub", lambda text, known=None: text)
    cases, dropped = _build()
    assert dropped and not any("zedquux" in decide_ops.case_yaml(c) for c in cases)


def test_every_case_is_a_valid_decide_case_with_its_label_source(tmp_path):
    cases, _ = _build()
    decide_ops.write_cases(cases, tmp_path)
    loaded = core.load_cases(tmp_path / "decide")
    assert len(loaded) == len(cases) == sum(WANT.values())
    for c in cases:
        assert c["label_source"] in decide_ops.LABEL_SOURCES and c["split"] in ("train", "holdout")
        assert c["id"].startswith("ops-") and c["date"]


def test_the_split_is_by_date_and_the_newest_cases_are_the_holdout():
    rng = random.Random(7)
    cases = [{"id": f"c{i}", "date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}"} for i in range(50)]
    rng.shuffle(cases)
    got = decide_ops.assign_split(cases, 0.2)
    train = [c["date"] for c in got if c["split"] == "train"]
    hold = [c["date"] for c in got if c["split"] == "holdout"]
    assert train and hold and max(train) < min(hold)
    assert hold == sorted(c["date"] for c in cases)[-len(hold):]
    assert 8 <= len(hold) <= 12


def test_a_split_never_puts_one_date_on_both_sides():
    got = decide_ops.assign_split([{"id": str(i), "date": "2026-11-01" if i < 6 else "2026-11-02"} for i in range(10)], 0.2)
    assert {c["split"] for c in got if c["date"] == "2026-11-02"} == {"holdout"}
    assert {c["split"] for c in got if c["date"] == "2026-11-01"} == {"train"}


def test_an_error_is_linked_only_to_a_rule_that_shares_its_identifiers():
    rows = decide_ops.parse_kb(_kb())
    assert len(decide_ops.link_errors(rows)) == 4
    for r in rows:
        if r["kind"] == "rule":
            r["fields"]["content"] = "FIXED unrelated words only here"
            r["head"] = r["head"].split(" about ")[0]
    assert decide_ops.link_errors(rows) == []


def test_a_rule_that_was_not_confirmed_fixed_is_no_label():
    rows = decide_ops.parse_kb(_kb().replace("FIXED", "SYMPTOM"))
    assert decide_ops.link_errors(rows) == []


def test_the_gold_answer_is_a_choice_and_ids_are_stable():
    first, _ = _build()
    again, _ = _build()
    assert [c["id"] for c in first] == [c["id"] for c in again]
    assert [c["schema"] for c in first] == [c["schema"] for c in again]
    for c in first:
        for name, spec in c["schema"].items():
            allowed = spec.get("choices") or [False, True]
            assert c["answers"][name] in allowed


def test_the_report_gives_each_source_a_wilson_interval_and_a_majority_baseline():
    meta = {f"c{i}": {"label_source": "routine_ok" if i < 6 else "negative_entry", "split": "train"} for i in range(10)}
    answers = {f"c{i}": {"needs_action": i < 8} for i in range(10)}
    results = [{"case_id": f"c{i}", "passed": i % 2 == 0} for i in range(10)]
    got = decide_ops.report(results, meta, answers)
    assert got["routine_ok"]["n"] == 6 and got["routine_ok"]["correct"] == 3
    assert got["routine_ok"]["majority_accuracy"] == 1.0
    assert got["all"]["majority_accuracy"] == 0.8
    lo, hi = got["all"]["wilson"]
    assert 0 < lo < 0.5 < hi < 1


def test_the_shipped_cases_load_are_clean_and_split_by_date():
    loaded = core.load_cases(SHIPPED / "decide")
    assert 90 <= len(loaded) <= 110 and len({c.id for c in loaded}) == len(loaded)
    meta = [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted((SHIPPED / "decide").glob("ops-*.yaml"))]
    by = {m["attribution"]["label_source"] for m in meta}
    assert by == set(decide_ops.LABEL_SOURCES)
    train = [m["attribution"]["date"] for m in meta if m["attribution"]["split"] == "train"]
    hold = [m["attribution"]["date"] for m in meta if m["attribution"]["split"] == "holdout"]
    assert train and hold and max(train) < min(hold)
    for m in meta:
        for s in decide_ops._strings([m["context"], m["params"], m["assert"]]):
            assert decide_ops.leaks(s, KNOWN) == [], (m["id"], s[:80])
    flags = {m["assert"]["answers"]["needs_action"] for m in meta if "needs_action" in m["assert"]["answers"]}
    assert flags == {True, False}


def test_report_reads_the_rows_of_an_evals_run_for_one_candidate(tmp_path, capsys):
    import json
    ids = [p.stem for p in sorted((SHIPPED / "decide").glob("ops-*.yaml"))]
    rows = [{"case_id": i, "candidate": c, "passed": c == "good"} for c in ("good", "bad") for i in ids]
    out = tmp_path / "results.json"
    out.write_text(json.dumps({"rows": rows}), encoding="utf-8")
    assert decide_ops.main(["report", str(out), "--candidate", "good"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["all"]["n"] == len(ids) and got["all"]["accuracy"] == 1.0
    assert set(decide_ops.LABEL_SOURCES) <= set(got) and {"split:train", "split:holdout"} <= set(got)


def test_a_store_without_the_log_tables_is_unread_not_an_empty_set_of_cases():
    from harness import store
    with pytest.raises(store.Unread) as got:
        decide_ops.routine_cases(sqlite3.connect(":memory:"), KNOWN)
    assert got.value.outcome == store.MISSING_TABLE


def test_the_build_command_reads_the_homes_store_and_stops_when_it_is_unread(tmp_path, capsys):
    pages = tmp_path / "pages.txt"
    pages.write_text(_kb(), encoding="utf-8")
    assert decide_ops.main(["build", "--kb", str(pages), "--out", str(tmp_path / "out")]) == 1
    assert "store UNREAD" in capsys.readouterr().err and not (tmp_path / "out").exists()


def test_the_builder_has_no_sqlite_of_its_own():
    assert "sqlite3" not in (ROOT / "evals" / "decide_ops.py").read_text(encoding="utf-8")


SCOPE = "a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null"


def _records(cases, kind):
    return {c["record"] for c in cases if c["record"].startswith(kind)}


@pytest.mark.gauntlet(SCOPE, site="evals/decide_ops.py:routine_cases:lane_probes")
def test_probe_rows_of_another_machine_or_an_unset_machine_are_left_out_of_a_scoped_build():
    conn = _db()
    conn.execute("INSERT INTO lane_probes VALUES (99, 1790000000, 'laneX', 'specX', 'up', 'r', 200, '', 1.0, NULL)")
    want = {"owner_decision": 0, "error_rule_fix": 0, "negative_entry": 0, "routine_ok": 99, "routine_flag": 99}
    every = _records(decide_ops.routine_cases(conn, KNOWN, want), "probe/")
    mine = _records(decide_ops.routine_cases(conn, KNOWN, want, 1), "probe/")
    assert "probe/99" in every
    assert mine and mine < every and "probe/99" not in mine
    assert mine == {f"probe/{n}" for n in range(6) if n % 2 == 1}


@pytest.mark.gauntlet(SCOPE, site="evals/decide_ops.py:routine_cases:jobs")
def test_job_rows_of_another_machine_or_an_unset_machine_are_left_out_of_a_scoped_build():
    conn = _db()
    conn.execute("INSERT INTO jobs VALUES (99, 'jobX', 'command', 'done', 0, '', '', 1790000000, 1790000060, NULL)")
    want = {"owner_decision": 0, "error_rule_fix": 0, "negative_entry": 0, "routine_ok": 99, "routine_flag": 99}
    every = _records(decide_ops.routine_cases(conn, KNOWN, want), "job/")
    mine = _records(decide_ops.routine_cases(conn, KNOWN, want, 0), "job/")
    assert "job/99" in every
    assert mine and mine < every and "job/99" not in mine
    assert mine == {f"job/{n}" for n in range(6) if n % 2 == 0}
