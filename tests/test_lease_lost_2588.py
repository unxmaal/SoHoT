"""A job's gpu lease is not mended from under a loader that still runs, and a job that stops for a lost lease is re-pended, not failed. #2588."""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from harness import exclusive, job_procs, job_state as js, paths, runs, serving_accept as sa
from harness import memory_store as ms
from harness import workqueue as wq
from tests import conftest
from tests.test_job_state_1728 import _exits
from tests.test_lease_half_moved_1952 import _job, _row

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(exclusive.HELD_ENV, raising=False)
    monkeypatch.delenv(exclusive.LEASE_ENV, raising=False)
    monkeypatch.delenv(wq.JOB_ENV, raising=False)


def _loading(job):
    """A process of the job that takes its lease for an eval and holds it until stopped."""
    code = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(REPO)!r})
        from harness import exclusive
        with exclusive.held("eval"):
            print("held", flush=True)
            time.sleep(120)
    """)
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                         env={**os.environ, exclusive.HELD_ENV: "", wq.JOB_ENV: str(job["id"])})
    assert p.stdout.readline().strip() == "held"
    return p


def _other_lock(monkeypatch, tmp_path):
    """This process sees a generation.lock of its own, as a repair run from a home that does not share the machine's does."""
    other = tmp_path / "serving" / "generation.lock"
    other.parent.mkdir()
    monkeypatch.setattr(exclusive, "lock_path", lambda: other)


def test_a_waiter_whose_lock_is_not_the_loader_s_does_not_mend_a_loader_that_still_runs(monkeypatch, tmp_path):
    job, lease = _job()
    loader = _loading(job)
    try:
        _other_lock(monkeypatch, tmp_path)
        conn = ms.connect()
        try:
            exclusive._reap(conn)
        finally:
            conn.close()
        assert exclusive.state_of(_row(lease["id"])) == exclusive.LOADING, "the live loader's lease stays loading"
        assert exclusive._beat(lease["id"]) is True, "so its next beat is still its own"
        monkeypatch.setattr(exclusive, "_taken", lambda path: False)  # and the lock this process sees is free
        assert exclusive.gpu_holder().get("job") == str(job["id"]), "and the machine still says whose GPU it is"
    finally:
        loader.terminate()
        loader.wait(timeout=conftest.CHILD_RUN_S)


def test_a_loader_that_died_has_its_lease_mended_whatever_lock_the_waiter_sees(monkeypatch, tmp_path):
    job, lease = _job()
    code = textwrap.dedent(f"""
        import os, sys
        sys.path.insert(0, {str(REPO)!r})
        from harness import exclusive
        with exclusive.held("eval"):
            os._exit(9)
    """)
    env = {**os.environ, exclusive.HELD_ENV: "", wq.JOB_ENV: str(job["id"])}
    assert subprocess.run([sys.executable, "-c", code], env=env, timeout=conftest.CHILD_RUN_S).returncode == 9
    _other_lock(monkeypatch, tmp_path)
    conn = ms.connect()
    try:
        exclusive._reap(conn)
    finally:
        conn.close()
    assert exclusive.state_of(_row(lease["id"])) == exclusive.RESERVED


def test_a_job_that_stops_for_its_lost_lease_says_so_beside_its_pid_file(monkeypatch):
    job = wq.add([sys.executable, "-c", "pass"], title="gpu job")
    monkeypatch.setenv(wq.JOB_ENV, str(job["id"]))
    killed = []
    monkeypatch.setattr(exclusive.os, "kill", lambda pid, sig: killed.append(sig))
    exclusive._lost("its lease lapsed, was released or changed hands")
    assert killed and js.LEASE_FLAG in job_procs._flags(job["id"])


def test_a_process_outside_the_queue_that_loses_its_lease_writes_no_flag(monkeypatch):
    monkeypatch.setattr(exclusive.os, "kill", lambda pid, sig: None)
    exclusive._lost("its lease lapsed, was released or changed hands")
    assert job_procs.lease_lost() is False


def test_a_signalled_exit_with_the_lease_flag_re_pends_where_it_failed_before():
    assert js.exit_move(143, {js.LEASE_FLAG}) == (js.PENDING, js.LEASE_LOST)
    assert js.exit_move(143, set()) == (js.FAILED, js.EXITED)
    assert js.exit_move(143, {js.LEASE_FLAG, js.CANCEL_FLAG}) == (js.CANCELLED, js.CANCEL), "a cancel still wins"


def test_a_queued_eval_that_stopped_itself_for_a_lost_lease_waits_again_with_its_run(monkeypatch):
    monkeypatch.setattr(runs, "for_job", lambda c, i: None)
    job = wq.add(["uv", "run", "python", "-m", "evals.run", "--modality", "image"], title="reverify", cwd=str(paths.home()))
    wq.run_one(wq.get(job["id"]), popen=_exits(143, js.LEASE_FLAG))
    got = wq.get(job["id"])
    assert (got["state"], got["reason"]) == (js.PENDING, js.LEASE_LOST), got["note"]
    assert got["note"].startswith("stopped at ") and "gpu lease" in got["note"]
    assert not job_procs._flags(job["id"]), "its flags are cleared for the next start"


@pytest.mark.gauntlet("two-durable-writes-with-no-repair-for-the-gap", site="harness/serving_accept.py:_simulated_lease")
def test_the_simulated_drill_holds_its_job_s_lease_beside_a_repair_that_does_not_share_the_lock(tmp_path):
    assert sa._simulated_lease(tmp_path / "ok", None) == (None, frozenset())
    assert sa._simulated_lease(tmp_path / "broken", "lease") == (143, frozenset()), "the planted fault stops the job with no flag"


def test_the_simulated_drill_job_fails_only_when_the_lease_loss_carries_no_flag(tmp_path):
    flagged = sa._drill_job(tmp_path, 0, [], (143, frozenset({js.LEASE_FLAG})))
    plain = sa._drill_job(tmp_path, 0, [], (143, frozenset()))
    assert (flagged["state"], flagged["reason"]) == (js.PENDING, js.LEASE_LOST)
    assert (plain["state"], plain["reason"]) == (js.FAILED, js.EXITED)
