"""A step cut for time is given more next time, and a step with no history borrows from one that runs the same suite. #2625"""
from __future__ import annotations

import json
import sys

import pytest

from harness import merge_gate as mg
from tests.test_merge_gate_2110 import _pass, world  # noqa: F401 - the fixture
from tests.test_merge_gate_2263 import Scoped

STEP = "make test-postgres"


def _history(rows: dict) -> None:
    (mg.root() / "steps.json").write_text(json.dumps(rows), encoding="utf-8")


def test_a_step_cut_at_its_budget_gets_double_that_next_time():
    mg._cut_at(STEP, mg.STEP_TIMEOUT_S)
    assert mg.step_budget(STEP) == mg.STEP_GROWTH * mg.STEP_TIMEOUT_S


def test_each_cut_doubles_again_until_the_ceiling():
    budget = mg.STEP_TIMEOUT_S
    for _ in range(8):
        mg._cut_at(STEP, budget)
        budget = mg.step_budget(STEP)
    assert budget == mg.STEP_CEILING_S


def test_a_real_cut_is_recorded_and_the_next_run_gets_the_larger_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(mg, "STEP_TIMEOUT_S", 0.3)
    argv = [sys.executable, "-c", "import time; time.sleep(5)"]
    with pytest.raises(mg.StepTimeout):
        mg._run(argv, tmp_path, {})
    assert mg.step_budget(mg._step_name(argv)) == pytest.approx(0.6)


def test_a_pass_ends_the_growth_a_cut_gave_the_step():
    mg._cut_at(STEP, mg.STEP_TIMEOUT_S)
    mg._stepped(STEP, 100)
    assert mg.step_cuts() == {} and mg.step_budget(STEP) == mg.STEP_TIMEOUT_S


def test_a_step_with_passing_history_and_no_cut_keeps_its_margin_budget():
    _history({STEP: [2000]})
    assert mg.step_budget(STEP) == mg.STEP_MARGIN * 2000


def test_a_cut_after_a_short_history_still_grows_the_budget():
    _history({STEP: [100]})
    mg._cut_at(STEP, mg.STEP_TIMEOUT_S)
    assert mg.step_budget(STEP) == mg.STEP_GROWTH * mg.STEP_TIMEOUT_S


def test_a_step_with_no_history_borrows_from_a_whole_suite_test_changed():
    _history({mg.WHOLE_TEST_CHANGED: [2830]})
    assert mg.step_budget(STEP) == mg.STEP_MARGIN * 2830 > mg.STEP_TIMEOUT_S


def test_a_step_with_no_history_borrows_from_mains_whole_suite_check():
    _history({"make check": [2500]})
    assert mg.step_budget(STEP) == mg.STEP_MARGIN * 2500


def test_a_test_changed_that_ran_only_some_tests_is_not_borrowed():
    _history({"make test-changed": [2830]})
    assert mg.step_budget(STEP) == mg.STEP_TIMEOUT_S


def test_a_step_with_its_own_passing_history_does_not_borrow():
    _history({STEP: [900], "make check": [2500]})
    assert mg.step_budget(STEP) == mg.STEP_TIMEOUT_S


def test_only_the_steps_that_run_the_whole_suite_borrow():
    _history({"make check": [2500]})
    assert mg.step_budget("make lint") == mg.STEP_TIMEOUT_S


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/merge_gate.py:step_cuts:except")
@pytest.mark.parametrize("junk", ["{", "[]", '{"make test-postgres": "slow"}', '{"make test-postgres": true}'])
def test_an_unreadable_cut_record_is_no_record(junk):
    (mg.root() / "step_cuts.json").write_text(junk, encoding="utf-8")
    assert mg.step_budget(STEP) == mg.STEP_TIMEOUT_S


def test_a_test_changed_that_fell_back_to_the_whole_suite_leaves_its_time_for_others_to_borrow(world, monkeypatch):
    now = [0.0]

    class Long(Scoped):
        def __call__(self, argv, cwd, env, capture=False):
            now[0] += 2830 if any("test-changed" in a for a in argv) else 0
            return super().__call__(argv, cwd, env, capture)

    monkeypatch.setattr(mg.time, "monotonic", lambda: now[0])
    world["pr"](7, {"x": "x\n"})
    _pass(world, Long(selected=False), only=7)
    assert mg.step_times()[mg.WHOLE_TEST_CHANGED] == [2830]
    assert mg.step_budget(STEP) == mg.STEP_MARGIN * 2830


def test_a_test_changed_that_ran_a_subset_leaves_nothing_to_borrow(world):
    world["pr"](7, {"x": "x\n"})
    _pass(world, Scoped(), only=7)
    assert mg.WHOLE_TEST_CHANGED not in mg.step_times()
