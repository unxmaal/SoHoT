"""Each active lane serves the model adopted for it, or says why not; `soh serving --adopted` fails on a silent difference. #2334."""
from __future__ import annotations

import pytest

from harness import adopt, cli, delegate, interactive, lane_served, router, routes, serving
from harness import memory_store as ms

URL = "http://127.0.0.1:18083"
BIG = "org/Qwen-Big"
TYPED = "mlx-community/Qwen2.5-7B-Instruct-4bit"
STEM = "Qwen2.5-7B-Instruct-Q4_K_M"


@pytest.fixture(autouse=True)
def _no_owner_step(monkeypatch):
    from harness import lanes
    monkeypatch.setattr(lanes, "PERCEPTUAL", ())


def _plan(spec=TYPED, why=f"its typed default ({BIG} has no GGUF build)", gone=BIG):
    entry = {**({interactive.FELL_BACK_KEY: gone} if gone else {}), "stem": STEM, "path": f"/m/{STEM}.gguf", "ctx": 16384, "slots": 2, "weights": 1, "kv": 1,
             "bytes": 6 * 1024 ** 3, "spec": spec, "served": f"llamacpp:{STEM}", "why": why}
    return {"url": URL, "bytes": entry["bytes"], "lanes": {"extract": entry}, "skipped": {}}


@pytest.fixture
def machine(monkeypatch):
    """A machine that adopted BIG for extract while its interactive server holds the typed Qwen2.5-7B build."""
    monkeypatch.delenv(interactive.KEY_ENV, raising=False)
    conn = ms.connect()
    ms.record(conn, ms.Seen(name=BIG, source="feeds", lane="extract", kind="weights", resolved=BIG))
    adopt.record(conn, adopt.Verdict("extract", TYPED, BIG, True, "won"))
    conn.close()
    monkeypatch.setattr(router, "statuses", lambda get=None, base="": {STEM: "loaded"} if serving.bare(base) == URL else {})
    return interactive.write(_plan())


def _rows(lane="extract"):
    with ms.connect() as conn:
        return {r["lane"]: r for r in lane_served.rows(conn, lanes=(lane,))}


def test_a_pinned_lane_serving_its_typed_default_is_an_explained_difference_naming_the_reason(machine):
    got = _rows()["extract"]
    assert got["adopted"] == BIG and got["served"] == f"llamacpp:{STEM}"
    assert got["verdict"] == lane_served.EXPLAINED and f"{BIG} has no GGUF build" in got["reason"]


def test_a_plan_whose_reason_does_not_name_the_adopted_model_leaves_the_difference_unexplained(machine):
    interactive.write(_plan(gone="org/Some-Other"))
    got = _rows()["extract"]
    assert got["verdict"] == lane_served.UNEXPLAINED and got["reason"] == ""


def test_a_plan_that_records_no_fallback_leaves_a_different_pin_unexplained(machine):
    interactive.write(_plan(spec=TYPED, why=f"its typed default ({BIG} has no GGUF build)", gone=""))
    assert _rows()["extract"]["verdict"] == lane_served.UNEXPLAINED


def test_a_lane_serving_its_adopted_model_is_the_same(machine):
    interactive.write(_plan(spec=BIG, why="the lane's model"))
    got = _rows()["extract"]
    assert got["verdict"] == lane_served.SAME and got["reason"] == ""


def test_a_window_answering_a_pinned_lane_from_the_cloud_is_explained(machine, monkeypatch):
    monkeypatch.setattr(interactive, "windowed", lambda now=None: True)
    got = _rows()["extract"]
    assert got["served"] == routes.CLOUD and got["verdict"] == lane_served.EXPLAINED
    assert got["reason"] == lane_served.WINDOW


def test_a_route_that_cannot_be_resolved_is_a_difference_not_a_crash(machine, monkeypatch):
    def refuse(lane, chosen=None, via=""):
        raise delegate.Refused("no engine")
    monkeypatch.setattr(delegate, "route", refuse)
    interactive.write({"url": URL, "lanes": {}})
    got = _rows()["extract"]
    assert got["served"].startswith("refused: no engine") and got["verdict"] == lane_served.UNEXPLAINED


def _only(monkeypatch, lane):
    real = lane_served.rows
    monkeypatch.setattr(lane_served, "rows", lambda conn: real(conn, lanes=(lane,)))


def test_soh_serving_adopted_exits_1_on_an_unexplained_difference_and_0_when_explained(machine, monkeypatch, capsys):
    _only(monkeypatch, "extract")
    assert cli.main(["serving", "--adopted"]) == 0
    assert "explained" in capsys.readouterr().out
    interactive.write(_plan(gone=""))
    assert cli.main(["serving", "--adopted"]) == 1
    out = capsys.readouterr().out
    assert "UNEXPLAINED" in out and "no reason recorded" in out


def test_soh_serving_adopted_exits_0_when_the_lane_serves_what_was_adopted(machine, monkeypatch, capsys):
    _only(monkeypatch, "extract")
    interactive.write(_plan(spec=BIG, why="the lane's model"))
    assert cli.main(["serving", "--adopted"]) == 0
    assert "same" in capsys.readouterr().out


def test_a_delegation_answered_by_a_fallback_reports_it_and_one_that_chose_its_model_does_not(machine):
    spec = f"llamacpp:{STEM}"
    got = delegate._fell_back("extract", spec, None)
    assert f"{BIG} has no GGUF build" in got["fallback"]
    assert delegate._fell_back("extract", spec, "org/chosen") == {}
    assert delegate._fell_back("code", spec, None) == {}
    interactive.write(_plan(gone=""))
    assert delegate._fell_back("extract", spec, None) == {}, "a pin that records no fallback reports none"
    assert "fallback" in pytest.importorskip("harness.mcp_server").LocalCompletion.model_fields


def test_the_plan_records_the_adopted_model_a_pin_stands_in_for_and_only_then():
    from pathlib import Path
    config = Path(__file__).resolve().parents[1] / "gateway" / "config.yaml"

    def sized(stem, models_dir, got=None):
        return {"stem": stem, "path": f"/m/{stem}.gguf", "ctx": 8192, "trained": 8192, "want": 0, "slots": 1,
                "demand": {}, "weights": 1, "kv": 1, "bytes": 1}
    defaults = {"extract": BIG, "decide": "imajev-4b-Q8_0"}
    got = interactive.choose(defaults, {"extract": TYPED, "decide": "imajev-4b-Q8_0"}, config, sized=sized)["lanes"]
    assert got["extract"][interactive.FELL_BACK_KEY] == BIG and got["extract"]["spec"] == TYPED
    assert interactive.FELL_BACK_KEY not in got["decide"]
