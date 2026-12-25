"""#2634: a store blip in a cleanup never replaces the exit in flight, and a signal's yield keeps the test weights."""
from __future__ import annotations

import argparse
import contextlib

import psycopg
import pytest

from evals import watch
from harness import interactive, test_weights
from harness.commands import common
from harness.commands import measure as measure_cmd

TERM = 143


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(interactive, "answer", contextlib.nullcontext)
    monkeypatch.setattr("time.sleep", lambda s: None)


def _yield_from(monkeypatch, fn_name):
    def _term(*a, **k):
        raise SystemExit(TERM)
    monkeypatch.setattr(measure_cmd, fn_name, _term)


def test_a_store_that_refuses_once_in_release_leaves_a_sigterm_exit_at_143(monkeypatch):
    calls = []

    def flaky(vid):
        calls.append(vid)
        if len(calls) == 1:
            raise psycopg.OperationalError("the database system is in recovery mode")

    monkeypatch.setattr(test_weights, "release_verdict", flaky)
    monkeypatch.setattr(measure_cmd, "yielded", lambda: False)
    _yield_from(monkeypatch, "_confirm_job")
    with pytest.raises(SystemExit) as stopped:
        measure_cmd.confirm_job(38696)
    assert stopped.value.code == TERM
    assert calls == [38696, 38696]


def test_a_store_that_stays_down_in_release_is_said_and_never_changes_the_exit(monkeypatch, capsys):
    def down(vid):
        raise psycopg.OperationalError("the database system is in recovery mode")

    monkeypatch.setattr(test_weights, "release_verdict", down)
    monkeypatch.setattr(measure_cmd, "yielded", lambda: False)
    monkeypatch.setattr(measure_cmd, "_confirm_job", lambda vid: 0)
    assert measure_cmd.confirm_job(1) == 0
    assert "left for the next run" in capsys.readouterr().out


def test_a_sigterm_yield_keeps_the_verdicts_test_weights_as_a_pause_does(monkeypatch):
    released = []
    monkeypatch.setattr(test_weights, "release_verdict", released.append)
    _yield_from(monkeypatch, "_confirm_job")
    with pytest.raises(SystemExit):
        measure_cmd.confirm_job(7)
    assert released == []
    monkeypatch.setattr(measure_cmd, "_confirm_job", lambda vid: watch.PAUSED)
    assert measure_cmd.confirm_job(7) == watch.PAUSED
    assert released == []
    monkeypatch.setattr(measure_cmd, "_confirm_job", lambda vid: 1)
    assert measure_cmd.confirm_job(7) == 1
    assert released == [7]


def test_a_plain_error_exit_still_releases_the_weights(monkeypatch):
    released = []
    monkeypatch.setattr(test_weights, "release_verdict", released.append)
    monkeypatch.setattr(measure_cmd, "_confirm_job", lambda vid: (_ for _ in ()).throw(SystemExit(2)))
    with pytest.raises(SystemExit) as stopped:
        measure_cmd.confirm_job(7)
    assert stopped.value.code == 2
    assert released == [7]


def test_a_sigterm_mid_measure_keeps_the_challengers_weights_and_a_blip_keeps_the_exit(monkeypatch):
    released = []
    monkeypatch.setattr(test_weights, "release", released.append)
    _yield_from(monkeypatch, "_measure")
    with pytest.raises(SystemExit) as stopped:
        measure_cmd._measure_and_adopt(argparse.Namespace(dry_run=False), {"name": "org/c"})
    assert stopped.value.code == TERM
    assert released == []

    def down(name):
        raise psycopg.OperationalError("recovery mode")

    monkeypatch.setattr(test_weights, "release", down)
    monkeypatch.setattr(measure_cmd, "_measure", lambda a, row, loaded, sweep=None: 1)
    assert measure_cmd._measure_and_adopt(argparse.Namespace(dry_run=False), {"name": "org/c"}) == 1


def test_a_lease_release_that_hits_a_blip_does_not_replace_the_loops_result(monkeypatch):
    from harness.commands import loop as loop_cmd
    monkeypatch.setattr(loop_cmd, "_release_lease", lambda who: (_ for _ in ()).throw(psycopg.OperationalError("down")))
    assert common.after_store_blip("the loop lease", loop_cmd._release_lease, "me", tries=1) is False


class _Conn:
    def commit(self):
        raise psycopg.OperationalError("the database system is in recovery mode")

    def close(self):
        pass


def _queue_next(monkeypatch, handoff):
    from harness import heartbeat
    from harness import memory_store as ms
    from harness.commands import loop_steps
    monkeypatch.setattr(ms, "connect", _Conn)
    monkeypatch.setattr(loop_steps, "queue", lambda *a, **k: {"id": 5, "existed": False})
    monkeypatch.setattr(heartbeat, "handoff", handoff)
    sweep = argparse.Namespace(halted=False, more=False)
    return loop_steps._next(argparse.Namespace(), loop_steps.STEPS[0], "c1", sweep, [], 0)


def test_a_commit_that_raises_while_a_sigterm_exit_is_in_flight_keeps_143(monkeypatch):
    def term(job_id, tier):
        raise SystemExit(TERM)

    with pytest.raises(SystemExit) as stopped:
        _queue_next(monkeypatch, term)
    assert stopped.value.code == TERM


def test_a_commit_that_raises_with_nothing_in_flight_still_fails_the_queueing(monkeypatch):
    with pytest.raises(psycopg.OperationalError):
        _queue_next(monkeypatch, lambda job_id, tier: None)
