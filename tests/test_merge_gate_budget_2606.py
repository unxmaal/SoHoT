"""A merge gate step's time budget follows what the step took lately, and a step cut for time is not tested, not failed. #2606"""
from __future__ import annotations

import json
import sys

import pytest

from harness import deploy_guard as g
from harness import merge_gate as mg
from tests.test_merge_gate_2110 import Suite, _pass, world  # noqa: F401

STEP = "make test-postgres"


def _history(rows: dict) -> None:
    (mg.root() / "steps.json").write_text(json.dumps(rows), encoding="utf-8")


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/merge_gate.py:_stepped")
def test_the_recorded_runs_keep_only_the_last_few_so_an_old_speed_ages_out():
    for n in range(mg.STEP_HISTORY + 3):
        mg._stepped(STEP, n * 10)
    assert mg.step_times() == {STEP: [n * 10 for n in range(3, mg.STEP_HISTORY + 3)]}


def test_a_step_with_no_history_gets_the_floor():
    assert mg.step_budget(STEP) == mg.STEP_TIMEOUT_S


def test_a_step_gets_the_margin_over_its_longest_recent_pass():
    _history({STEP: [900, 2127, 1300]})
    assert mg.step_budget(STEP) == mg.STEP_MARGIN * 2127 > mg.STEP_TIMEOUT_S


def test_a_short_history_never_takes_a_step_below_the_floor():
    _history({STEP: [20, 30]})
    assert mg.step_budget(STEP) == mg.STEP_TIMEOUT_S


def test_a_long_history_never_takes_a_step_past_the_ceiling(monkeypatch):
    _history({STEP: [mg.STEP_CEILING_S]})
    assert mg.step_budget(STEP) == mg.STEP_CEILING_S


def test_one_steps_history_does_not_size_another():
    _history({"make check": [3000]})
    assert mg.step_budget("make lint") == mg.STEP_TIMEOUT_S


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/merge_gate.py:step_times:except")
@pytest.mark.parametrize("junk", ["{", "[]", '{"make test-postgres": "slow"}', '{"make test-postgres": [null, "x"]}'])
def test_an_unreadable_history_is_no_history(junk):
    (mg.root() / "steps.json").write_text(junk, encoding="utf-8")
    assert mg.step_budget(STEP) == mg.STEP_TIMEOUT_S
    mg._stepped(STEP, 90)
    assert mg.step_times() == {STEP: [90]}


def test_a_passing_step_is_recorded_and_a_failing_one_is_not(tmp_path):
    ok = [sys.executable, "-c", "pass"]
    assert mg._run(ok, tmp_path, {})[0] == 0
    assert mg._run([sys.executable, "-c", "raise SystemExit(3)"], tmp_path, {})[0] == 3
    assert list(mg.step_times()) == [mg._step_name(ok)]


def test_a_step_that_ran_long_before_is_given_room_to_run_long_again(tmp_path, monkeypatch):
    monkeypatch.setattr(mg, "STEP_TIMEOUT_S", 0.5)
    argv = [sys.executable, "-c", "import time; time.sleep(1.5)"]
    with pytest.raises(mg.StepTimeout):
        mg._run(argv, tmp_path, {})
    _history({mg._step_name(argv): [2]})
    assert mg._run(argv, tmp_path, {})[0] == 0


def test_a_step_cut_for_time_does_not_stretch_its_own_history(tmp_path, monkeypatch):
    monkeypatch.setattr(mg, "STEP_TIMEOUT_S", 0.3)
    argv = [sys.executable, "-c", "import time; time.sleep(5)"]
    with pytest.raises(mg.StepTimeout):
        mg._run(argv, tmp_path, {})
    assert mg.step_times() == {}


def test_a_timed_out_step_names_itself_and_its_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(mg, "STEP_TIMEOUT_S", 0.3)
    log = tmp_path / "x.log"
    with pytest.raises(mg.StepTimeout, match=r"timed out after 0s$") as got:
        mg._run([sys.executable, "-c", "import time; time.sleep(5)"], tmp_path, {}, log=log)
    assert isinstance(got.value, mg.GateError) and "timed out after 0s" in log.read_text(encoding="utf-8")


class Slow(Suite):
    def __init__(self, step: str = "test-postgres", fail: bool = False):
        super().__init__()
        self.step, self.fail = step, fail

    def __call__(self, argv, cwd, env, capture=False):
        if self.step in " ".join(argv):
            if self.fail:
                return 1, ""
            raise mg.StepTimeout(f"make {self.step} timed out after 5400s")
        return super().__call__(argv, cwd, env, capture)


def test_a_step_cut_for_time_posts_error_not_failure(world):
    head = world["pr"](7, {".github/workflows/ci.yml": "jobs: {}\n"})
    rows, _ = _pass(world, Slow(), only=7)
    state, text = world["hub"].said(head)[-1]
    assert rows[0]["state"] == mg.ERROR and state == "error"
    assert text.endswith("not tested: make test-postgres timed out after 5400s")


def test_a_step_that_fails_still_posts_failure(world):
    head = world["pr"](7, {".github/workflows/ci.yml": "jobs: {}\n"})
    _pass(world, Slow(fail=True), only=7)
    assert world["hub"].said(head)[-1][0] == "failure"


def test_a_tree_cut_for_time_is_tested_again_and_its_error_refuses_a_deploy_meanwhile(world):
    head = world["pr"](7, {"x": "x\n"})
    sha = world["squash"]("add x (#7)", {"x": "x\n"})
    _pass(world, Slow(step="make PYTEST_N=6 precheck"), only=7)
    assert world["hub"].said(head)[-1][0] == "error"
    ok, why, _ = g.judge(sha, world["hub"], repo=world["live"])
    assert not ok and "error" in why
    _pass(world, only=7)
    assert world["hub"].said(head)[-1][0] == "success"
    assert g.judge(sha, world["hub"], repo=world["live"])[0]
