"""#2463: web and svg serve the code lane's model; one config file says so and every consumer reads it, and a code win must not regress them."""
from __future__ import annotations

import re
import types
from pathlib import Path

import pytest

from harness import adopt, adoption_state as st, baseline, candidates, canary, incumbent_fill, lane_gate, lane_served, lanes, parked_jobs, rank, reasons, reverify
from harness import memory_store as ms
from harness import workqueue as wq
from tests import conftest

USES_FOLLOW_CONFIG = True
ROOT = Path(__file__).resolve().parent.parent
STUDIO = {"fingerprint": "Mac17,15/macOS/arm64", "hw_model": "Mac17,15", "os": "macOS-27", "arch": "arm64",
          "memory_gb": 96.0, "accelerator": "unified 96GB", "runtimes": "cpu,mlx", "ceiling_gb": 66.0}
OLD, ORNITH, NEXT = "org/code-old", "llamacpp:Ornith-1.5-35B-Q4_K_M", "org/code-next"
TYPED = {"code": OLD, "web": "org/web-old", "svg": "org/svg-old"}


@pytest.fixture
def conn(tmp_path, monkeypatch):
    conftest.stand_in_machine(monkeypatch, STUDIO)
    monkeypatch.setattr("harness.winners.typed", lambda: dict(TYPED))
    c = ms.connect()
    ms.remember_machine(c)
    c.commit()
    yield c
    c.close()


def _adopt(conn, lane, spec):
    cid = candidates.ensure(conn, spec, lane=lane)
    return st.move(conn, lane, st.ADOPT, cid, how=adopt.MEASURED, machine_id=ms.machine_row(conn))


def _follow(monkeypatch, **pairs):
    for lane in list(lanes.FOLLOWS):
        monkeypatch.delitem(lanes.FOLLOWS, lane)
    for lane, target in pairs.items():
        monkeypatch.setitem(lanes.FOLLOWS, lane, target)


def test_the_config_file_makes_web_and_svg_follow_code_and_nothing_else():
    assert lanes.load_follows() == {"web": "code", "svg": "code"}
    assert lanes.followers("code") == ["web", "svg"] and lanes.follows("code") == ""
    assert lanes.is_closed("web") and not lanes.is_closed("code") and not lanes.is_closed("image")


def test_a_config_with_a_stray_lane_no_reason_or_a_chain_is_refused(tmp_path):
    f = tmp_path / "f.toml"
    for text, why in (('[nonesuch]\nfollows = "code"\nwhy = "x"\n', "nonesuch"),
                      ('[web]\nfollows = "code"\n', "needs a `why`"),
                      ('[web]\nfollows = "web"\nwhy = "x"\n', "follow a lane that follows"),
                      ('[web]\nfollows = "svg"\nwhy = "x"\n[svg]\nfollows = "code"\nwhy = "x"\n', "follow a lane that follows")):
        f.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            lanes.load_follows(f)
    f.write_text("", encoding="utf-8")
    assert lanes.load_follows(f) == {}


def test_only_the_lanes_module_reads_the_follow_file():
    readers = [p.name for p in (ROOT / "harness").rglob("*.py") if "lane_follows" in p.read_text(encoding="utf-8")]
    assert readers == ["lanes.py"]


def test_the_toml_tables_are_the_lanes_that_follow():
    text = (ROOT / "harness" / "lane_follows.toml").read_text(encoding="utf-8")
    assert sorted(re.findall(r"^\[(\w+)\]", text, re.M)) == sorted(lanes.FOLLOWS) == ["svg", "web"]


def test_web_and_svg_resolve_to_whatever_code_serves_and_follow_a_later_adoption(conn):
    assert adopt.lane_defaults(conn, typed=dict(TYPED)) == {"code": OLD, "web": OLD, "svg": OLD}
    _adopt(conn, "code", ORNITH)
    assert adopt.lane_defaults(conn, typed=dict(TYPED)) == {"code": ORNITH, "web": ORNITH, "svg": ORNITH}
    _adopt(conn, "code", NEXT)
    got = adopt.lane_defaults(conn, typed=dict(TYPED))
    assert got == {"code": NEXT, "web": NEXT, "svg": NEXT}
    assert adopt.default_for("web", TYPED["web"], conn) == NEXT == adopt.default_for("svg", TYPED["svg"], conn)
    assert st.serving(conn, "web", typed=dict(TYPED)).state == st.FOLLOWS
    assert "follows the code lane" in st.serving(conn, "svg", typed=dict(TYPED)).says()


def test_a_lane_that_follows_resolves_with_no_typed_default_for_its_target(conn):
    _adopt(conn, "code", ORNITH)
    assert adopt.default_for("web", "org/web-old", conn) == ORNITH
    st.withdraw(conn, "code", "test")
    assert adopt.default_for("web", "org/web-old", conn) == OLD


def test_an_old_adoption_of_a_following_lane_is_ignored_and_no_new_one_is_written(conn):
    cid = candidates.ensure(conn, "org/web-adopted", lane="web")
    conn.execute("INSERT INTO adoptions (lane, candidate_id, machine_id, how, adopted_at, all_machines, move, why, leaves) "
                 "VALUES ('web', ?, ?, 'measured', 1.0, 0, 'adopt', 'old', 0)", (cid, ms.machine_row(conn)))
    conn.commit()
    assert adopt.default_for("web", "org/web-old", conn) == OLD
    assert "web" not in adopt.current(conn)
    with pytest.raises(st.IllegalMove, match="follows the code lane"):
        _adopt(conn, "web", "org/web-new")


def test_a_measured_win_in_a_following_lane_is_declined_not_adopted(conn):
    v = adopt.Verdict("web", "org/web-old", "org/web-new", True, "beat it")
    vid = adopt.record(conn, v, spec="org/web-new")
    assert "web" not in adopt.current(conn)
    assert "follows the code lane" in conn.execute("SELECT detail FROM verdicts WHERE id = ?", (vid,)).fetchone()["detail"]


def test_the_probe_and_serving_report_keep_a_following_lane_and_compare_it_with_codes_model(conn, monkeypatch):
    from harness import serving_probe as sp
    assert {"web", "svg"} <= set(sp.active_lanes())
    _adopt(conn, "code", ORNITH)
    monkeypatch.setattr(lane_served, "served_spec", lambda lane: ORNITH)
    got = {r["lane"]: r for r in lane_served.rows(conn, ("code", "web", "svg"), typed=dict(TYPED))}
    assert {r["verdict"] for r in got.values()} == {lane_served.SAME}
    assert got["web"]["state"] == st.FOLLOWS and got["web"]["adopted"] == ORNITH


def test_a_following_lane_is_answered_by_the_resident_code_model(monkeypatch):
    from harness import interactive
    seen = []
    monkeypatch.setattr(interactive, "node_route", lambda lane, config=None: None)
    monkeypatch.setattr(interactive, "holds", lambda lane, get=None: seen.append(lane) or None)
    interactive.route("web")
    assert seen == ["code"]


def test_the_status_features_name_the_lane_a_following_lane_follows():
    from harness import features
    got = {r["name"]: r for r in features.lanes_rows({"code": ORNITH, "web": ORNITH}, {"code": {}}, [])}
    assert got["web"]["state"] == got["code"]["state"] and "follows the code lane" in got["web"]["by"]


def _gate(lane):
    return lane_gate.Gate(lane, 0.5, 0.1, 10, 14, 4, 10, inc_spec="s", unmeasured=("c1",))


def test_every_consumer_skips_the_following_lanes(conn):
    rows = [{"name": "a", "lane": "web"}, {"name": "b", "lane": "svg"}, {"name": "c", "lane": "code"}]
    assert [r["name"] for r in lane_gate.keep(conn, rows)[0]] == ["c"]
    assert "follows the code lane" in lane_gate.hold_back(conn, "a", "web")
    assert {"web", "svg"}.isdisjoint(lane_gate.gates(conn))
    assert rank.priority_of("web") == 0.0 and rank.priority_of("svg") == 0.0 and rank.priority_of("code") > 0.0
    assert incumbent_fill.plan(conn, 0.0, gates={"web": _gate("web"), "svg": _gate("svg")}) == []
    assert {p.lane for p in canary.unparked([types.SimpleNamespace(lane=n) for n in ("web", "svg", "code")])} == {"code"}
    assert {"web", "svg"}.isdisjoint(reverify.served(conn))


def test_queued_reverify_and_fill_jobs_of_a_following_lane_are_named_and_cancelled_with_the_reason(conn):
    ev = ["uv", "run", "python", "-m", "evals.run", "--modality"]
    web = wq.add([*ev, "web", "--candidates", "x"], title="reverify web: x", requested_by="reverify")
    svg = wq.add([*ev, "svg", "--split", "holdout"], title="fill svg: x", requested_by="incumbent-fill")
    code = wq.add([*ev, "code", "--candidates", "y"], title="reverify code: y", requested_by="reverify")
    assert {j["id"] for j in parked_jobs.cancel(conn, dry_run=True)} == {web["id"], svg["id"]}
    parked_jobs.cancel(conn)
    for j in (web, svg):
        row = wq.get(j["id"], conn=conn)
        assert row["state"] == "cancelled" and "follows the code lane" in row["note"]
    assert wq.get(code["id"], conn=conn)["state"] == "pending"


def test_one_question_one_answer_every_consumer_reads_the_same_follow_table(conn, monkeypatch):
    """Make extract follow code and web follow nothing in the table alone: each consumer follows, so none keeps its own list."""
    _follow(monkeypatch, extract="code")
    typed = {**TYPED, "extract": "org/extract-old"}
    gate_x, gate_w = _gate("extract"), _gate("web")
    answers = {
        "table": st.serving(conn, "extract", typed=typed).state == st.FOLLOWS and st.serving(conn, "web", typed=typed).state != st.FOLLOWS,
        "defaults": adopt.lane_defaults(conn, typed=typed)["extract"] == OLD,
        "rank": rank.priority_of("extract") == 0.0 and rank.priority_of("web") > 0.0,
        "gate": not lane_gate.keep(conn, [{"name": "a", "lane": "extract"}])[0]
        and bool(lane_gate.keep(conn, [{"name": "a", "lane": "web"}])[0]),
        "fill": [e["lane"] for e in incumbent_fill.plan(conn, 0.0, gates={"extract": gate_x, "web": gate_w})] == ["web"],
        "canary": {p.lane for p in canary.unparked([types.SimpleNamespace(lane=n) for n in ("extract", "web")])} == {"web"},
        "reverify": "extract" not in reverify.served(conn) and "web" in reverify.served(conn),
        "jobs": [j["lane"] for j in parked_jobs.queued(conn)] == [] and parked_jobs.lane_of({"argv": ["--modality", "extract"]}) == "extract"
        and lanes.is_closed("extract") and not lanes.is_closed("web"),
        "writer": _writer_refuses(conn, "extract") and not _writer_refuses(conn, "web"),
    }
    assert {k for k, v in answers.items() if not v} == set()


def _writer_refuses(conn, lane) -> bool:
    try:
        _adopt(conn, lane, f"org/{lane}-x")
    except st.IllegalMove:
        return True
    return False


CHALLENGER = "org/code-challenger"
EXAM_IDS = frozenset(f"web-{i:03d}" for i in range(40))


def _rows(key, passes):
    return [{"case_id": c, "candidate": key, "passed": i < passes, "seconds": 1.0, "peak_kb": 0, "detail": "", "output": None,
             "artifact_path": None, "warnings": [], "metrics": {}} for i, c in enumerate(sorted(EXAM_IDS))]


def _sat(store_run, conn, lane, inc_passes, ch_passes, digest="exam2463"):
    store_run(f"{lane}-holdout", lane, rows=_rows(OLD, inc_passes) + _rows(CHALLENGER, ch_passes),
              specs={OLD: OLD, CHALLENGER: CHALLENGER}, cases_digest=digest, conn=conn)


@pytest.fixture
def exam(monkeypatch):
    asked = []
    monkeypatch.setattr(baseline, "exam", lambda lane, split="all", repeat=1, suite=None: asked.append((lane, split)) or (EXAM_IDS, "exam2463"))
    return asked


def _code_win():
    return adopt.Verdict("code", OLD, CHALLENGER, True, "beats it on code, 30 gained against 4 lost", adopt.MEASURED)


def test_a_code_challenger_better_on_code_but_worse_on_web_is_not_adopted(conn, store_run, exam):
    _sat(store_run, conn, "web", 34, 12)
    _sat(store_run, conn, "svg", 20, 24)
    vid = adopt.record(conn, _code_win(), spec=CHALLENGER)
    assert "code" not in adopt.current(conn)
    got = conn.execute("SELECT outcome, detail, failure_class FROM verdicts WHERE id = ?", (vid,)).fetchone()
    assert "web lane follows it" in got["detail"] and "significantly worse" in got["detail"] and "svg lane follows" not in got["detail"]
    assert got["failure_class"] == reasons.INCONCLUSIVE


def test_a_code_challenger_not_worse_on_web_or_svg_is_adopted_and_both_follow_it(conn, store_run, exam):
    _sat(store_run, conn, "web", 30, 31)
    _sat(store_run, conn, "svg", 24, 24)
    adopt.record(conn, _code_win(), spec=CHALLENGER)
    assert adopt.current(conn)["code"]["spec"] == CHALLENGER
    assert adopt.lane_defaults(conn, typed=dict(TYPED)) == {"code": CHALLENGER, "web": CHALLENGER, "svg": CHALLENGER}


def test_a_code_challenger_that_has_not_sat_the_follower_exam_waits_and_says_which_run(conn, store_run, exam):
    _sat(store_run, conn, "web", 30, 31)
    adopt.record(conn, _code_win(), spec=CHALLENGER)
    assert "code" not in adopt.current(conn)
    why = conn.execute("SELECT detail FROM verdicts ORDER BY id DESC").fetchone()["detail"]
    assert "svg holdout" in adopt.follower_regression(conn, "svg", OLD, CHALLENGER) and "--modality svg" in adopt.follower_regression(conn, "svg", OLD, CHALLENGER)
    assert "svg" in why


def test_the_margin_is_the_one_adopt_applies_to_any_loss(conn, store_run, exam, monkeypatch):
    _sat(store_run, conn, "web", 34, 12)
    assert adopt.follower_regression(conn, "web", OLD, CHALLENGER)
    seen = []
    real = adopt._worse
    monkeypatch.setattr(adopt, "_worse", lambda *a, **k: seen.append((a[3], a[4] if len(a) > 4 else k.get("alpha"))) or real(*a, **k))
    adopt.follower_regression(conn, "web", OLD, CHALLENGER)
    assert seen == [("web", adopt.alpha_for())]


def test_a_by_hand_adoption_of_code_is_not_held_by_the_follower_exams(conn, exam):
    v = adopt.Verdict("code", OLD, CHALLENGER, True, "owner's choice", adopt.BY_HAND, forced=True)
    adopt.record(conn, v, spec=CHALLENGER)
    assert adopt.current(conn)["code"]["spec"] == CHALLENGER


def test_the_follower_exam_asked_for_is_the_followers_own_holdout(conn, store_run, exam):
    _sat(store_run, conn, "web", 30, 31)
    assert adopt.follower_regression(conn, "web", OLD, CHALLENGER) == ""
    assert exam == [("web", "holdout")]


def test_a_follower_missing_both_sides_names_both(conn, exam):
    why = adopt.follower_regression(conn, "web", OLD, CHALLENGER)
    assert f"{OLD}, {CHALLENGER} has not sat the web holdout" in why and f"--candidates {OLD},{CHALLENGER}" in why


def test_the_guard_declines_with_every_field_of_the_win_kept_and_each_follower_named(conn, store_run, exam):
    _sat(store_run, conn, "web", 34, 12)
    _sat(store_run, conn, "svg", 34, 12)
    win = adopt.Verdict("code", OLD, "an-alias", True, "won", adopt.MEASURED, evidence={"k": 1})
    got = adopt._follower_guard(conn, win, CHALLENGER)
    assert (got.lane, got.incumbent, got.challenger, got.adopt, got.how, got.failure_class, got.evidence) == (
        "code", OLD, "an-alias", False, adopt.MEASURED, reasons.INCONCLUSIVE, {"k": 1})
    assert "the web lane follows it" in got.why and "; the svg lane follows it" in got.why and got.why.endswith("(won)")
    assert "significantly worse" in got.why


def test_the_guard_judges_the_spec_that_ran_not_the_verdicts_name_and_falls_back_to_the_name(conn, store_run, exam):
    _sat(store_run, conn, "web", 34, 12)
    _sat(store_run, conn, "svg", 30, 30)
    win = adopt.Verdict("code", OLD, "an-alias", True, "won", adopt.MEASURED)
    assert "significantly worse" in adopt._follower_guard(conn, win, CHALLENGER).why
    assert "has not sat" in adopt._follower_guard(conn, win, "").why
    vid = adopt.record(conn, win, spec=CHALLENGER)
    assert "significantly worse" in conn.execute("SELECT detail FROM verdicts WHERE id = ?", (vid,)).fetchone()["detail"]


def test_the_guard_passes_a_loss_a_by_hand_win_and_a_lane_nobody_follows_unchanged(conn, exam):
    for v in (adopt.Verdict("code", OLD, CHALLENGER, False, "lost", adopt.MEASURED),
              adopt.Verdict("code", OLD, CHALLENGER, True, "hand", adopt.BY_HAND),
              adopt.Verdict("image", OLD, CHALLENGER, True, "won", adopt.MEASURED)):
        assert adopt._follower_guard(conn, v, CHALLENGER) is v
    assert exam == []


def test_the_follows_guard_declines_a_win_keeping_every_field_and_passes_the_rest_unchanged():
    win = adopt.Verdict("web", OLD, CHALLENGER, True, "won", adopt.MEASURED, failure_class="x", evidence={"k": 1})
    got = adopt._follows_guard(win)
    assert (got.lane, got.incumbent, got.challenger, got.adopt, got.how, got.failure_class, got.evidence) == (
        "web", OLD, CHALLENGER, False, adopt.MEASURED, "x", {"k": 1})
    assert got.why == f"not adopted: the web lane follows the code lane: it serves that lane's model (won)"
    for v in (adopt.Verdict("web", OLD, CHALLENGER, False, "lost", adopt.MEASURED),
              adopt.Verdict("web", OLD, CHALLENGER, True, "hand", adopt.BY_HAND),
              adopt.Verdict("code", OLD, CHALLENGER, True, "won", adopt.MEASURED)):
        assert adopt._follows_guard(v) is v


def test_an_alpha_given_is_the_level_the_follower_is_judged_at(conn, store_run, exam):
    _sat(store_run, conn, "web", 34, 12)
    assert adopt.follower_regression(conn, "web", OLD, CHALLENGER)
    assert adopt.follower_regression(conn, "web", OLD, CHALLENGER, alpha=0.0) == ""
