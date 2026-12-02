"""A sweep step that exits nonzero names its cause on its last line; a source that timed out is deferred; a window restore after the measure work is not the step's failure. #2272."""
from __future__ import annotations

import argparse
import contextlib

import httpx
import pytest

from harness import benchmarks as bm
from harness import heartbeat as hb
from harness import memory_store as ms
from harness import workqueue as wq
from harness.commands import benchmarks as benchmarks_cmd
from harness.commands import discover as discover_cmd
from harness.commands import loop as loop_cmd
from harness.commands import loop_steps as steps
from harness import screen_window
from test_sweep_handoff_1865 import _ns


def test_a_sweep_step_whose_tier_failed_says_which_on_its_last_line(monkeypatch, capsys):
    monkeypatch.setattr(discover_cmd, "SOURCE_TIERS", ("benchmarks",))
    monkeypatch.setattr(discover_cmd, "_report_benchmarks", lambda a: 1)
    monkeypatch.setattr(loop_cmd, "_beat", lambda tier, **kw: hb.beat(tier, step=1))
    steps.queue_cycle(_ns())
    first = wq.pending()[0]
    monkeypatch.setenv(wq.JOB_ENV, str(int(first["id"])))
    capsys.readouterr()
    rc = steps.run_step(_ns(step="sweep", cycle=steps._cycle_of(first["argv"]), json=False))
    last = capsys.readouterr().err.strip().splitlines()[-1]
    assert rc == 1
    assert "sweep" in last and "exited 1" in last and "sweep benchmarks tier" in last


@pytest.mark.parametrize("exc", [TimeoutError(60, "Operation timed out"), httpx.ConnectTimeout("t")])
def test_a_registry_that_does_not_answer_is_deferred_and_the_tier_exits_0(monkeypatch, exc):
    def get(url, params=None):
        raise exc
    monkeypatch.setattr(bm, "_get_json", get)
    assert benchmarks_cmd.sweep_report(argparse.Namespace(lane="code", force=True, json=False)) == 0
    assert ms.source_row(ms.connect(), "benchmarks:huggingface:code")["last_status"] == ms.DEFERRED


def test_a_registry_that_answers_with_garbage_still_fails_the_tier(monkeypatch):
    def get(url, params=None):
        raise ValueError("not json")
    monkeypatch.setattr(bm, "_get_json", get)
    assert benchmarks_cmd.sweep_report(argparse.Namespace(lane="code", force=True, json=False)) == 1


def _window(monkeypatch, enter_ok: bool):
    @contextlib.contextmanager
    def window(*a, **kw):
        if not enter_ok:
            raise screen_window.Refused("a stem stayed resident on the interactive server")
        yield []
        raise screen_window.Refused("Qwen did not load back in 600 s")
    monkeypatch.setattr(screen_window, "idle_release", window)
    monkeypatch.setattr(loop_cmd, "_queued_lanes", lambda *a: {"code"})
    monkeypatch.setattr(loop_cmd, "_pinned_incumbents", lambda q: set())
    monkeypatch.setattr(loop_cmd.measure_cmd, "take_incumbents", lambda want: None)
    monkeypatch.setattr(loop_cmd, "_measure_queued", lambda *a: 0)
    monkeypatch.setattr(loop_cmd, "_beat", lambda tier, **kw: None)


def test_a_window_that_failed_to_restore_after_the_measure_work_ran_is_not_a_failed_step(monkeypatch):
    _window(monkeypatch, enter_ok=True)
    failed: list = []
    assert loop_cmd._measure(argparse.Namespace(top=0, lane=""), None, failed) == 0
    assert failed == []


def test_a_window_that_could_not_open_still_fails_the_step(monkeypatch):
    _window(monkeypatch, enter_ok=False)
    failed: list = []
    assert loop_cmd._measure(argparse.Namespace(top=0, lane=""), None, failed) == 1
    assert failed == ["restore the interactive server's pinned set"]
