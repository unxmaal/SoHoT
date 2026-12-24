"""A step cut for time posts the time cut even when the process group will not take the signal. #2620"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from harness import merge_gate as mg
from tests.test_merge_gate_2110 import Suite, _pass, world  # noqa: F401 - the fixture


def _deny_groups(monkeypatch):
    def refuse(pgid, sig):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(mg.os, "killpg", refuse)


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/merge_gate.py:_signal_alone:except")
def test_a_group_that_will_not_take_the_signal_still_ends_the_step(tmp_path, monkeypatch):
    _deny_groups(monkeypatch)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=tmp_path, start_new_session=True)
    mg._end(proc)
    assert proc.returncode is not None


def test_a_cut_that_cannot_be_recorded_still_raises_the_timeout(tmp_path, monkeypatch):
    def refuse(name, budget):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(mg, "_cut_at", refuse)
    monkeypatch.setattr(mg, "STEP_TIMEOUT_S", 0.3)
    log = tmp_path / "x.log"
    with pytest.raises(mg.StepTimeout, match=r"timed out after 0s$"):
        mg._run([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path, {}, log=log)
    assert "the cut was not recorded" in log.read_text(encoding="utf-8")


def test_a_step_cut_while_its_group_refuses_the_signal_raises_the_timeout_not_the_errno(tmp_path, monkeypatch):
    _deny_groups(monkeypatch)
    monkeypatch.setattr(mg, "STEP_TIMEOUT_S", 0.3)
    with pytest.raises(mg.StepTimeout, match=r"timed out after 0s$"):
        mg._run([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path, {})


def test_a_child_that_ignores_the_signal_and_a_group_that_refuses_it_do_not_hang_the_cut(tmp_path, monkeypatch):
    _deny_groups(monkeypatch)
    monkeypatch.setattr(mg, "KILL_GRACE_S", 0.2)
    code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(5)"
    proc = subprocess.Popen([sys.executable, "-c", code], cwd=tmp_path, start_new_session=True)
    mg._end(proc)
    assert proc.returncode is not None


class Cut(Suite):
    def __call__(self, argv, cwd, env, capture=False):
        if "test-postgres" in " ".join(argv):
            return mg._run([sys.executable, "-c", "import time; time.sleep(60)"], cwd, env)
        return super().__call__(argv, cwd, env, capture)


def test_the_status_a_cut_step_posts_names_the_time_cut_not_the_errno(world, monkeypatch):
    _deny_groups(monkeypatch)
    monkeypatch.setattr(mg, "STEP_TIMEOUT_S", 0.3)
    monkeypatch.setattr(mg, "_step_name", lambda argv: "make test-postgres")
    head = world["pr"](7, {".github/workflows/ci.yml": "jobs: {}\n"})
    rows, _ = _pass(world, Cut(), only=7)
    state, text = world["hub"].said(head)[-1]
    assert state == "error" and rows[0]["state"] == mg.ERROR
    assert "timed out after 0s" in text and "not permitted" not in text
