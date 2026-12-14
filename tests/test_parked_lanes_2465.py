"""#2465: one config file parks lanes, and every consumer reads it: serving probe, discovery, reverify, canary, fills, residency, status page."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness import canary, family, incumbent_fill, interactive, lane_gate, lanes, parked_jobs, rank, serving_probe as sp, status_view
from harness import workqueue as wq
from tests.test_reverify import conn, on  # noqa: F401

USES_PARKED_CONFIG = True
PARKED = ("ocr", "pii", "claims", "video", "music", "tts", "stt", "retrieval")
KEPT = ("image", "code", "repo", "agent", "extract", "decide")
ROOT = Path(__file__).resolve().parent.parent


def test_the_config_file_parks_exactly_the_eight_lanes_and_keeps_the_rest_active():
    assert set(lanes.load_parked()) == set(PARKED)
    assert all(lanes.is_parked(ln) for ln in PARKED) and not any(lanes.is_parked(ln) for ln in KEPT)
    assert lanes.parked_line() == "parked: " + ", ".join(ln for ln in lanes.ALL if ln in PARKED)


def test_a_config_naming_no_lane_or_giving_no_reason_is_refused(tmp_path):
    f = tmp_path / "p.yaml"
    f.write_text("[nonesuch]\nwhy = \"x\"\n", encoding="utf-8")
    with pytest.raises(ValueError, match="nonesuch"):
        lanes.load_parked(f)
    f.write_text("[video]\nuntil = \"later\"\n", encoding="utf-8")
    with pytest.raises(ValueError, match="needs a `why`"):
        lanes.load_parked(f)
    f.write_text("", encoding="utf-8")
    assert lanes.load_parked(f) == {}


def test_only_the_lanes_module_reads_the_parked_file():
    readers = [p.name for p in (ROOT / "harness").rglob("*.py") if "parked_lanes" in p.read_text(encoding="utf-8")]
    assert readers == ["lanes.py"]


def _unpark(monkeypatch, *names):
    for n in names:
        monkeypatch.delitem(lanes.PARKED, n)


def _park(monkeypatch, *names):
    for n in names:
        monkeypatch.setitem(lanes.PARKED, n, ("test", "later"))


def test_the_probe_calls_no_parked_lane_and_report_lists_none(monkeypatch):
    assert not {"ocr", "pii"} & set(sp.active_lanes()) and {"image", "code", "repo"} <= set(sp.active_lanes())
    assert set(sp.report([], 1.0)) == set(sp.active_lanes())
    _unpark(monkeypatch, "ocr", "pii")
    assert {"ocr", "pii"} <= set(sp.active_lanes()) and {"ocr", "pii"} <= set(sp.report([], 1.0))


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/serving_probe.py:parked_by:except")
def test_the_probe_leaves_the_lanes_the_serving_machine_names_uncalled():
    class C:
        def call(self, tool, args, timeout):
            return {"structuredContent": {"result": ["ocr", "pii"]}}

    assert sp.parked_by(C(), [sp.PARKED_TOOL]) == {"ocr", "pii"}
    assert sp.parked_by(C(), ["code"]) is None

    class Down:
        def call(self, tool, args, timeout):
            raise sp.Failed("boom")

    assert sp.parked_by(Down(), [sp.PARKED_TOOL]) is None


def test_the_serving_machine_names_its_parked_lanes_and_drops_their_shipped_rows():
    from harness import mcp_server
    assert set(mcp_server.serving_parked()) == set(PARKED)
    row = {"at": 1, "seconds": 1, "ok": True}
    assert mcp_server.serving_rows([{**row, "lane": "ocr"}, {**row, "lane": "code"}]) == 1


def test_serving_adopted_compares_active_lanes_only(conn):  # noqa: F811
    from harness import lane_served
    assert {r["lane"] for r in lane_served.rows(conn)} == set(sp.active_lanes())


def test_rank_gives_a_parked_lane_no_priority_and_no_queue_place(monkeypatch, conn):  # noqa: F811
    assert rank.priority_of("video") == 0.0 and rank.priority_of("code") > 0.0
    rows = [{"name": "org/clip-model", "lane": "video", "times": 3}, {"name": "org/coder-7b", "lane": "code", "times": 3}]
    kw = dict(serving=(), measured_lanes=(), ceiling_gib=64.0, incumbents_by_lane={}, bases_by_lane={}, standing=family.Standing(),
              passed={}, trace=False, conn=conn)
    assert [r["name"] for r in rank.rank(rows, **kw) if rank.lane_of(r)] == ["org/coder-7b"]
    _unpark(monkeypatch, "video")
    assert {r["name"] for r in rank.rank(rows, **kw)} == {"org/clip-model", "org/coder-7b"}
    assert rank.priority_of("video") > 0.0


def test_the_lane_gate_holds_back_a_parked_lane_and_measures_no_gate_for_it(monkeypatch, conn):  # noqa: F811
    rows = [{"name": "a", "lane": "tts"}, {"name": "b", "lane": "code"}]
    assert [r["name"] for r in lane_gate.keep(conn, rows, say=None)[0]] == ["b"]
    assert "parked" in lane_gate.hold_back(conn, "a", "tts")
    assert "tts" not in lane_gate.gates(conn) and "tts" not in {g["lane"] for g in lane_gate.status(conn)["closed"]}
    _unpark(monkeypatch, "tts")
    assert {r["name"] for r in lane_gate.keep(conn, rows, say=None)[0]} == {"a", "b"}


def test_no_incumbent_fill_is_planned_for_a_parked_lane(monkeypatch, conn):  # noqa: F811
    gate = lane_gate.Gate("video", 0.5, 0.1, 10, 14, 4, 10, inc_spec="h3", unmeasured=("c1", "c2"))
    assert incumbent_fill.plan(conn, 0.0, gates={"video": gate}) == []
    _unpark(monkeypatch, "video")
    assert [e["lane"] for e in incumbent_fill.plan(conn, 0.0, gates={"video": gate})] == ["video"]


def test_the_weekly_canary_leaves_a_parked_lanes_plants_and_replays(monkeypatch):
    assert {p.lane for p in canary.unparked(canary.PLANTS)} == {"code"}
    assert {r.lane for r in canary.unparked(canary.REPLAYS)} == {"repo", "code"}
    _unpark(monkeypatch, "stt")
    assert {"stt"} <= {p.lane for p in canary.unparked(canary.PLANTS)}


def test_residency_keeps_a_parked_interactive_lane_unloaded(monkeypatch):
    _park(monkeypatch, "decide")
    got = interactive.choose({"decide": "m-decide", "extract": "m-extract", "code": "m-code"}, {}, sized=lambda *a, **k: None)
    assert "parked" in got["skipped"]["decide"] and "decide" not in got["lanes"]


def test_the_status_page_folds_parked_lanes_into_one_line():
    rows = [{"kind": "lane", "name": n, "state": "parked", "by": "x", "since": None} for n in ("ocr", "tts")]
    rows.append({"kind": "lane", "name": "code", "state": "on", "by": "x", "since": None})
    html = status_view._features({"rows": rows, "as_of": 1.0}, 2.0)
    assert "parked: ocr, tts" in html and "data-parked='lanes'" in html
    assert "<span class='fn'>ocr</span>" not in html and "<span class='fn'>code</span>" in html


def test_a_parked_lane_command_still_runs_and_says_it_is_parked(capsys):
    from harness.commands import common
    common.parked_note("tts")
    common.parked_note("code")
    out = capsys.readouterr().out
    assert "tts lane is parked" in out and "code" not in out


def _job(argv, by, title="t"):
    return wq.add(argv, title=title, requested_by=by)


def test_queued_reverify_and_fill_jobs_of_a_parked_lane_are_cancelled_with_the_reason(monkeypatch, conn):  # noqa: F811
    ev = ["uv", "run", "python", "-m", "evals.run", "--modality"]
    rv = _job([*ev, "ocr", "--candidates", "x"], "reverify", "reverify ocr: x")
    fill = _job([*ev, "video", "--split", "holdout"], "incumbent-fill", "fill video: h3")
    keep_lane = _job([*ev, "code", "--candidates", "y"], "reverify", "reverify code: y")
    other = _job([*ev, "ocr", "--candidates", "x"], "cli", "a hand-queued ocr run")
    got = {j["id"] for j in parked_jobs.cancel(conn, dry_run=True)}
    assert got == {rv["id"], fill["id"]}
    assert wq.get(rv["id"], conn=conn)["state"] == "pending"
    done = parked_jobs.cancel(conn)
    assert {j["id"] for j in done} == got
    for j in (rv, fill):
        row = wq.get(j["id"], conn=conn)
        assert row["state"] == "cancelled" and "lane is parked" in row["note"]
    assert wq.get(keep_lane["id"], conn=conn)["state"] == "pending" and wq.get(other["id"], conn=conn)["state"] == "pending"
    assert parked_jobs.cancel(conn) == []


def test_unparking_a_lane_leaves_its_queued_jobs_alone(monkeypatch, conn):  # noqa: F811
    j = _job(["python", "-m", "evals.run", "--modality", "video"], "reverify")
    _unpark(monkeypatch, "video")
    assert parked_jobs.queued(conn) == [] and wq.get(j["id"], conn=conn)["state"] == "pending"


def test_one_question_one_answer_every_consumer_reads_the_same_set(monkeypatch, conn):  # noqa: F811
    """Park a kept lane and unpark a parked one in the table alone: each consumer follows, so none keeps its own list."""
    _park(monkeypatch, "code")
    _unpark(monkeypatch, "video")
    gate = lane_gate.Gate("code", 0.5, 0.1, 10, 14, 4, 10, inc_spec="s", unmeasured=("c1",))
    vgate = lane_gate.Gate("video", 0.5, 0.1, 10, 14, 4, 10, inc_spec="s", unmeasured=("c1",))
    answers = {
        "probe": "code" not in sp.active_lanes() and "video" not in sp.active_lanes(),
        "rank": rank.priority_of("code") == 0.0 and rank.priority_of("video") > 0.0,
        "gate": not lane_gate.keep(conn, [{"name": "a", "lane": "code"}])[0] and bool(lane_gate.keep(conn, [{"name": "a", "lane": "video"}])[0]),
        "fill": [e["lane"] for e in incumbent_fill.plan(conn, 0.0, gates={"code": gate, "video": vgate})] == ["video"],
        "canary": {p.lane for p in canary.unparked(canary.PLANTS)} == set(),
        "residency": "decide" in interactive.choose({"decide": "m"}, {}, sized=lambda *a, **k: None)["skipped"]
        and "parked" not in interactive.choose({"code": "m"}, {}, sized=lambda *a, **k: None)["skipped"].get("extract", ""),
        "line": lanes.parked_line(("code", "video")) == "parked: code",
    }
    assert {k for k, v in answers.items() if not v} == set()


def test_the_yaml_lines_are_the_issue_list():
    text = (ROOT / "harness" / "parked_lanes.toml").read_text(encoding="utf-8")
    assert sorted(re.findall(r"^\[(\w+)\]", text, re.M)) == sorted(PARKED)
