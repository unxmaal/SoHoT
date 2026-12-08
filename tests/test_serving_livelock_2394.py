"""#2394: a probe's agent call never cuts an eval case; a case cut over several jobs pauses the run, and a run that makes no progress yields its turn."""
import argparse

import pytest

from evals import watch
from harness import ceiling, delegate, paused, purpose, serve_lease
from harness import memory_store as ms
from harness.commands import loop as loop_cmd
from harness.commands import loop_steps as steps
from harness.commands import measure as measure_cmd
from tests.test_resume_813 import CH, Eval, _measure, _rows, _sweep, world  # noqa: F401


mcp_server = pytest.importorskip("harness.mcp_server")


@pytest.mark.parametrize("tag, serves, probes", [(purpose.SMOKE, False, True), (purpose.WORK, True, False)])
def test_an_agent_call_cuts_a_case_only_for_a_client_not_for_the_serving_probe(monkeypatch, tag, serves, probes):
    seen = []
    monkeypatch.setattr(delegate, "_serving", lambda *a: seen.append(a[3:]))
    with purpose.using(tag):
        mcp_server._agent_serving(object(), 10)
    assert seen == [(None, serves, probes)]


COPY = "a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates"


def _eye(out, case="lc3457"):
    eye = watch.Watch(outdir=out, left={"k": 5})
    eye.cuts.clear()
    return eye


def test_cuts_of_one_case_add_up_over_the_jobs_of_a_run(tmp_path):
    for job in range(serve_lease.CUT_TRIES - 1):
        _eye(tmp_path).cut("k", "lc3457", f"job {job}")
    with pytest.raises(watch.Deferred) as got:
        _eye(tmp_path).cut("k", "lc3457", "the last try")
    assert got.value.reason == serve_lease.SERVING_PAUSE and f"cut {serve_lease.CUT_TRIES} times" in got.value.why


def test_cuts_of_other_cases_and_of_another_run_do_not_add_up(tmp_path):
    for i in range(serve_lease.CUT_TRIES + 1):
        _eye(tmp_path).cut("k", f"c{i}", "x")
    for i in range(serve_lease.CUT_TRIES):
        (tmp_path / f"run{i}").mkdir()
        _eye(tmp_path / f"run{i}").cut("k", "c", "x")


@pytest.mark.gauntlet(COPY, site="evals/watch.py:Watch._cut_count")
@pytest.mark.gauntlet(COPY, site="evals/watch.py:Watch.finished")
def test_the_cuts_of_a_case_that_finished_no_longer_count_toward_the_knob(tmp_path):
    for _ in range(serve_lease.CUT_TRIES - 1):
        _eye(tmp_path).cut("k", "c", "x")
    _eye(tmp_path).finished("k", "c")
    for _ in range(serve_lease.CUT_TRIES - 1):
        _eye(tmp_path).cut("k", "c", "x")
    with pytest.raises(watch.Deferred):
        _eye(tmp_path).cut("k", "c", "x")


@pytest.mark.gauntlet(COPY, site="evals/watch.py:Watch._cut_count")
def test_a_case_that_finishes_under_attempt_clears_its_count(tmp_path):
    import types

    from evals import run as R
    eye = watch.Watch(outdir=tmp_path, yielder=serve_lease.Yielder(""), left={"k": 5})
    for _ in range(serve_lease.CUT_TRIES - 1):
        eye.cut("k", "c", "x")
    assert R._attempt(eye, "k", "c", lambda: types.SimpleNamespace(metrics={}, warnings=[])) is not None
    for _ in range(serve_lease.CUT_TRIES - 1):
        eye.cut("k", "c", "x")


def test_a_fresh_run_in_the_directory_forgets_the_cuts_of_the_last(tmp_path):
    for _ in range(serve_lease.CUT_TRIES - 1):
        _eye(tmp_path).cut("k", "c", "x")
    watch.Checkpoint(tmp_path, {"x": 1})
    _eye(tmp_path).cut("k", "c", "x")


def test_a_job_that_finished_no_case_marks_its_pause_and_a_progress_job_clears_it(monkeypatch, world):
    fake = Eval(rows=_rows(10))
    monkeypatch.setattr(measure_cmd, "_launch", fake)
    first, again, more = _sweep(), _sweep(), _sweep()
    _measure(first)
    _measure(again)
    conn = world()
    try:
        assert [r["why"].endswith(paused.NO_PROGRESS) for r in conn.execute("SELECT why FROM paused_runs")] == [True]
        fake.rows = _rows(30)
        _measure(more)
        assert [r["why"].endswith(paused.NO_PROGRESS) for r in conn.execute("SELECT why FROM paused_runs")] == [False]
    finally:
        conn.close()
    assert (first.stalled, again.stalled, more.stalled) == ("", CH, "")


def test_the_next_sweep_reads_the_stall_from_the_pause_not_from_its_sentence(monkeypatch, world):
    monkeypatch.setattr(measure_cmd, "_launch", Eval(rows=_rows(10)))
    _measure(_sweep())
    _measure(_sweep())
    fresh = [{"name": "org/fresh", "lane": "code"}]
    conn = world()
    try:
        conn.execute("UPDATE paused_runs SET why = 'paused at 20/40 case(s)'")
        conn.commit()
        assert [r["name"] for r in measure_cmd.resume_first(conn, fresh)] == ["org/fresh", CH]
        _measure(_sweep())
        conn.execute("UPDATE paused_runs SET why = ?", (f"paused; {paused.NO_PROGRESS}",))
        conn.execute("UPDATE paused_runs SET looks = REPLACE(looks, 'true', 'false')")
        conn.commit()
        assert [r["name"] for r in measure_cmd.resume_first(conn, fresh)] == [CH, "org/fresh"]
    finally:
        conn.close()


def test_a_stalled_pause_waits_behind_the_fresh_candidates(monkeypatch, world):
    monkeypatch.setattr(measure_cmd, "_launch", Eval(rows=_rows(10)))
    _measure(_sweep())
    fresh = [{"name": "org/fresh", "lane": "code"}]
    conn = world()
    try:
        assert [r["name"] for r in measure_cmd.resume_first(conn, fresh)] == [CH, "org/fresh"]
        _measure(_sweep())
        assert [r["name"] for r in measure_cmd.resume_first(conn, fresh)] == ["org/fresh", CH]
    finally:
        conn.close()


def test_a_stalled_measure_is_counted_as_a_failed_try_and_three_stop_the_sweep(monkeypatch, capsys):
    def stalled(a, row, sweep):
        sweep.stalled = row["name"]
        return watch.PAUSED
    monkeypatch.setattr(measure_cmd, "_measure_and_adopt", stalled)
    monkeypatch.setattr(loop_cmd.repo_gate, "args_for", lambda a, row: a)
    failed = []
    assert loop_cmd._measure_all(argparse.Namespace(lane=""), [{"name": "n", "lane": "code"}], _sweep(), failed) == 0
    label = f"measure n{ceiling.STALLED}"
    assert failed == [label]
    assert steps._worn([label] * (steps.MEASURE_TRIES - 1)) == ""
    assert steps._worn([label] * steps.MEASURE_TRIES) == label
