"""The hostile drill holds above its floor by a margin and the simulation shows the watchdog acting on it (#2573)."""
import json

import pytest

from harness import drill, drill_memory as dm, serving_accept as sa

NORMAL = 1
LIVE = dm.Reading(NORMAL, 38.61)


def _record(root):
    return json.loads((root / "simulated" / drill.RECORD).read_text(encoding="utf-8"))


def _rows(got):
    return {c["id"]: c for c in got["criteria"]}


def test_a_model_that_leaves_less_than_the_floor_and_margin_does_not_fit():
    assert "margin" in dm.fits(22.16, LIVE, 0.0)
    assert dm.fits(22.16, LIVE, 0.0, margin=0.0) == ""
    assert dm.fits(19.6, LIVE, 0.0) == ""


def test_choose_passes_over_the_model_that_left_the_hold_half_a_gib_above_the_floor():
    cands = [{"stem": "qwopus", "gib": 22.16}, {"stem": "mid", "gib": 12.0}]
    got = drill.choose(cands, 20.54, LIVE, 0.0)
    assert got["stem"] == "mid" and got["skipped_target"]["stem"] == "qwopus"
    old = drill.choose(cands, 20.54, LIVE, 0.0, margin=0.0)
    assert old["stem"] == "qwopus" and "skipped_target" not in old


@pytest.mark.parametrize("free,want", [(19.5, dm.AT_MARGIN), (20.5, dm.GROW), (16.5, dm.AT_FLOOR)])
def test_growth_stops_at_the_margin_above_the_floor(free, want):
    assert dm.judge(dm.Reading(NORMAL, free), 0.0, 1.0) == want


def test_the_margin_never_moves_the_safety_abort():
    assert dm.judge(dm.Reading(NORMAL, 15.9), 0.0, 1.0) == dm.FLOOR_ABORT
    assert dm.judge(dm.Reading(NORMAL, 16.0), 0.0, 1.0) == dm.AT_FLOOR


def test_without_the_margin_the_simulation_reproduces_run_6981(tmp_path, monkeypatch):
    monkeypatch.setattr(dm, "MARGIN_GIB", 0.0)
    got, _ = sa.simulate(tmp_path)
    rec = _record(tmp_path)
    assert sa.failed(got) == ["contention", "resumed"]
    assert (rec["outcome"], rec["abort"]) == ("aborted-for-safety", "floor_crossed")
    st = rec["stages"]
    assert st["free"]["before"]["free_gib"] == 38.61 and st["load"]["stem"] == "big" and st["load"]["gib"] == 22.16
    assert st["load"]["leftover_gib"] == 20.54 and rec["limits"]["serving_leftover_gib"] == 50.24 and rec["limits"]["cap_gib"] == 24.0
    assert st["grow"]["stopped_by"] == dm.AT_FLOOR and st["grow"]["steps"] == []
    assert rec["peak"]["level"] == NORMAL and 16.8 < rec["peak"]["free_gib"] < 17.0
    assert 180 < rec["ended"] - rec["started"] < 277


def test_the_run_ends_before_the_first_watchdog_wake_so_no_pause_row_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(dm, "MARGIN_GIB", 0.0)
    sa.simulate(tmp_path)
    assert not (tmp_path / "simulated" / "pause").exists()


def test_with_the_margin_the_drill_holds_to_a_wake_and_the_contention_criterion_pauses_it(tmp_path):
    got, _ = sa.simulate(tmp_path)
    rec = _record(tmp_path)
    assert got["overall"] == "PASS", sa.failed(got)
    assert rec["outcome"] == "paused" and rec["ended"] - rec["started"] >= sa._Machine.FIRST_WAKE_S
    assert (tmp_path / "simulated" / "pause").read_text(encoding="utf-8").split()[-1] == "contention"
    assert "pending (contention_pause) after its contention pause" in _rows(got)["resumed"]["evidence"]
    assert _rows(got)["memory"]["status"] == "N/A" and "not reachable on this host" in _rows(got)["memory"]["evidence"]
    assert "1 contention pause row(s), 0 memory pause row(s)" in _rows(got)["contention"]["evidence"]


def test_the_held_run_never_comes_within_the_margin_of_what_it_was_given(tmp_path):
    sa.simulate(tmp_path)
    rec = _record(tmp_path)
    assert rec["stages"]["load"]["stem"] == "mid" and rec["stages"]["grow"]["stopped_by"] == dm.AT_MARGIN
    assert rec["peak"]["free_gib"] >= dm.FLOOR_GIB + dm.MARGIN_GIB - dm.step_gib()


def test_a_watchdog_that_judges_nothing_leaves_the_drill_held_through_two_wakes_before_the_floor_ends_it(tmp_path):
    got, _ = sa.simulate(tmp_path, "watchdog")
    rec = _record(tmp_path)
    assert "contention" in sa.failed(got) and rec["abort"] == dm.FLOOR_ABORT
    assert rec["ended"] - rec["started"] >= sa._Machine.FIRST_WAKE_S + sa._Machine.WAKE_EVERY_S
