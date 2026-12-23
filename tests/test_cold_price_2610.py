"""#2610: a lane with no measured seconds for a model prices it from the model's other lanes, then a similar-size model, before the reply-budget bound."""
import argparse
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from harness import completion, measure_gain, paths, power, runs
from harness import memory_store as ms
from harness.commands import measure as measure_cmd

REAL_DB = os.environ.get("SOH_COLD_PRICE_DB", "")
SIDES = 2


def _ns():
    return argparse.Namespace(repeat=1, effect=0.4, power_budget_min=10_000_000)


def _rows(lane, spec, seconds, per_case=2):
    from harness import holdout
    split = holdout.for_lane(lane)
    return [{"case_id": f"{c}#{k}", "candidate": spec, "passed": k % 2 == 0, "seconds": seconds, "peak_kb": 0, "detail": ""}
            for c in (*split.dev, *split.holdout) for k in range(1, per_case + 1)]


def _budget(lane):
    return {"max_tokens": completion.budget(lane)}


def _est(lane, challenger, store_run, inc_seconds=10.0):
    store_run("inc-1", lane, rows=_rows(lane, "inc", inc_seconds), receipt=_budget(lane))
    return measure_cmd._plan(_ns(), lane, "inc", challenger)[1].estimate


def test_a_model_measured_on_another_lane_is_priced_at_those_seconds(store_run):
    store_run("ch-web", "web", rows=_rows("web", "Ch-4B", 3.0), receipt=_budget("web"))
    est = _est("code", "Ch-4B", store_run)
    assert est["challenger_source"] == "other-lane" and est["challenger_s"] == pytest.approx(3.0)
    assert "web" in est["challenger_basis"]


def test_other_lane_seconds_over_the_lanes_whole_budget_bound_leave_the_bound_in_force(store_run):
    over = power.estimated_seconds("code") * 2
    store_run("ch-web", "web", rows=_rows("web", "Ch-4B", over), receipt=_budget("web"))
    est = _est("code", "Ch-4B", store_run)
    assert est["challenger_source"] == "floor"


def test_a_model_never_measured_is_priced_from_a_similar_size_model_in_the_lane_scaled_by_size(store_run):
    store_run("o-1", "code", rows=_rows("code", "Other-5B", 12.0), receipt=_budget("code"))
    est = _est("code", "Ch-4B", store_run)
    assert est["challenger_source"] == "similar-size" and est["challenger_s"] == pytest.approx(12.0 * 4 / 5)
    assert "Other-5B" in est["challenger_basis"]


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/power.py:similar_size_seconds:runs")
def test_a_similar_size_price_reads_this_lane_and_this_machine_only(store_run):
    store_run("o-web", "web", rows=_rows("web", "Other-5B", 12.0), receipt=_budget("web"))
    store_run("o-box", "code", rows=_rows("code", "Other-5B", 12.0), hw_model="OtherBox1,1", receipt=_budget("code"))
    store_run("o-cut", "code", rows=_rows("code", "Other-5B", 12.0), receipt={"max_tokens": 1000})
    assert _est("code", "Ch-4B", store_run)["challenger_source"] == "floor"
    store_run("o-1", "code", rows=_rows("code", "Other-5B", 12.0), receipt=_budget("code"))
    assert measure_cmd._plan(_ns(), "code", "inc", "Ch-4B")[1].estimate["challenger_source"] == "similar-size"


def test_a_model_far_from_every_measured_size_falls_to_the_bound(store_run):
    store_run("o-1", "code", rows=_rows("code", "Other-40B", 12.0), receipt=_budget("code"))
    assert _est("code", "Ch-4B", store_run)["challenger_source"] == "floor"
    from harness import cuts
    conn = ms.connect()
    try:
        assert conn.execute(f"SELECT COUNT(*) AS n FROM {cuts.TABLE} WHERE knob = 'similar_size_factor'").fetchone()["n"] == 1
    finally:
        conn.close()


def test_a_cold_incumbent_is_priced_from_its_other_lane_seconds(store_run):
    store_run("inc-web", "web", rows=_rows("web", "inc", 7.0), receipt=_budget("web"))
    conn = ms.connect()
    try:
        _, _, est = power.pair_cost(conn, "code", incumbent="inc", incumbent_spec="inc", incumbent_s=None,
                                    settings=(completion.budget("code"), ()), machines=runs.here(conn))
        cold = power.pair_cost(conn, "code", incumbent="nobody", incumbent_spec="nobody", incumbent_s=None,
                               settings=(completion.budget("code"), ()), machines=runs.here(conn))[2]
    finally:
        conn.close()
    assert est["incumbent_source"] == "other-lane" and est["incumbent_s"] == pytest.approx(7.0)
    assert cold["incumbent_source"] == "estimated"


def test_a_row_of_another_machine_does_not_price_this_one(store_run):
    store_run("ch-web", "web", rows=_rows("web", "Ch-4B", 3.0), hw_model="OtherBox1,1", receipt=_budget("web"))
    assert _est("code", "Ch-4B", store_run)["challenger_source"] == "floor"


@pytest.mark.parametrize("inc,ch,want", [
    ("measured", "exam", "measured"), ("other-lane", "exam", "other-lane"), ("measured", "similar-size", "similar-size"),
    ("other-lane", "similar-size", "similar-size"), ("measured", "floor", "bound"), ("estimated", "other-lane", "bound"),
    ("unknown", "exam", "bound")])
def test_the_basis_is_bound_when_either_side_is_a_bound_and_otherwise_the_weakest_estimate(inc, ch, want):
    assert measure_gain.basis_of({"incumbent_source": inc, "challenger_source": ch}) == want


def test_only_a_bound_basis_marks_a_gain_bounded():
    for basis, bounded in (("bound", True), ("other-lane", False), ("similar-size", False), ("measured", False)):
        why = {**measure_gain.BASIS_WHY, "bound": measure_gain.BOUND_WHY, "measured": ""}[basis]
        gain = measure_gain.Gain("n", "code", 0.0, 1.0, 0.1, 0.0, 20.0, why=why)
        assert gain.bounded is bounded and gain.basis == basis
    assert measure_gain.Gain("n", "code", 0.0, 1.0, 0.1, 0.0, None, why="x").basis == ""


def test_minutes_carries_the_basis_through_a_cold_price(store_run, monkeypatch):
    from harness import adopt, holdout, screen
    from types import SimpleNamespace
    monkeypatch.setattr(holdout, "for_lane", lambda lane: SimpleNamespace(holdout=[1] * 10))
    monkeypatch.setattr(adopt, "default_for", lambda lane, typed, conn=None: "inc")
    monkeypatch.setattr(screen, "candidate_for", lambda lane, name, attaches="", conn=None: name)
    conn = ms.connect()
    try:
        for source, why in (("other-lane", measure_gain.BASIS_WHY["other-lane"]), ("similar-size", measure_gain.BASIS_WHY["similar-size"]),
                            ("floor", measure_gain.BOUND_WHY)):
            monkeypatch.setattr(measure_cmd, "priced", lambda s, lane, inc, spec, src=source: (None, 60.0, 2.0, {"incumbent_source": "measured", "challenger_source": src}))
            mins, got = measure_gain.minutes(conn, {"name": "m", "lane": "code"}, "code")
            assert mins == pytest.approx(20.0) and got == why
    finally:
        conn.close()


@pytest.mark.skipif(not REAL_DB, reason="SOH_COLD_PRICE_DB names a copy of the live store")
@pytest.mark.parametrize("lane", ["web", "code"])
def test_a_cold_four_b_best_of_prices_within_three_times_the_real_runs(lane, tmp_path, monkeypatch):
    from harness import adopt, holdout, screen, winners
    home = tmp_path / "home"
    home.mkdir()
    shutil.copy(REAL_DB, home / "discovery.db")
    monkeypatch.setenv(paths.ENV_VAR, str(home))
    real = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
    seen = [r[0] for r in real.execute(
        "SELECT AVG(x.seconds) FROM results x WHERE x.run_id IN (427, 479) AND x.candidate LIKE 'best-of-3/%' GROUP BY x.run_id")]
    real.close()
    low, high = min(seen) / 3, max(seen) * 3
    conn = ms.connect()
    try:
        spec = "best-of:3:mlx-community/Qwen3-4B-Instruct-2507-4bit"
        inc = adopt.default_for(lane, winners.typed().get(lane, ""), conn=conn)
        inc_spec = screen.candidate_for(lane, inc, conn=conn) or inc
        _, per_call, calls, est = measure_cmd.priced(conn, lane, inc_spec, spec)
        mins, _ = measure_gain.minutes(conn, {"name": spec, "lane": lane}, lane)
        cases = len(holdout.for_lane(lane).holdout)
    finally:
        conn.close()
    side = est["challenger_s"] * est["challenger_calls"]
    assert low <= side <= high, (side, est)
    assert low <= mins * 60 / cases <= high * SIDES, (mins, est)
    if lane == "code":
        assert est["challenger_source"] in ("other-lane", "similar-size")
