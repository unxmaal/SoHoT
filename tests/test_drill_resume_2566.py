"""A drill job the watchdog paused is resumed or re-pended by the queue, never failed as needing a person (#2566)."""
import time

from harness import job_state as js
from harness import memory_store as ms
from harness import paused_jobs, serving_accept as sa, workqueue as wq
from tests.test_paused_jobs_1764 import NORMAL, WARN, _pauses, _paused, _settle

DRILL = ["uv", "run", "soh", "drill", "hostile", "--out", "/x/hostile-1"]


def test_a_drill_launch_resumes_with_its_own_argv():
    assert paused_jobs.resume_argv(ms.connect(), {"argv": DRILL}) == DRILL
    assert paused_jobs.resume_argv(ms.connect(), {"argv": ["uv", "run", "soh", "drill", "report", "x"]}) is None


def test_a_drill_paused_for_memory_waits_for_normal_pressure_then_is_re_pended():
    job = _paused(DRILL, "memory_sustained")
    assert (job["state"], job["reason"]) == (wq.PAUSED, js.MEMORY_PAUSE)
    assert _settle(time.time(), WARN) == [] and wq.get(job["id"])["state"] == wq.PAUSED
    assert [g["reason"] for g in _settle(time.time(), NORMAL)] == [js.RESUMED]
    got = wq.get(job["id"])
    assert (got["state"], got["argv"]) == (wq.PENDING, DRILL)


def test_a_drill_paused_for_a_served_client_is_re_pended_with_its_argv():
    job = wq.add(DRILL, title="drill")
    wq.run_one(wq.get(job["id"]), popen=_pauses(job, "contention"))
    got = wq.get(job["id"])
    assert (got["state"], got["reason"], got["argv"]) == (wq.PENDING, js.CONTENTION_PAUSE, DRILL)


def test_the_simulation_leaves_the_paused_drill_job_resumable(tmp_path):
    got, _ = sa.simulate(tmp_path)
    row = next(c for c in got["criteria"] if c["id"] == "resumed")
    assert row["status"] == "PASS" and "pending (contention_pause)" in row["evidence"], row


def test_the_simulation_fails_the_resumed_criterion_for_a_job_that_would_need_a_person(tmp_path, monkeypatch):
    monkeypatch.setattr(paused_jobs, "resume_argv", lambda conn, job: None)
    monkeypatch.setattr(js, "exit_move", lambda rc, flags, handed_off=False, contended=False: (js.PAUSED, js.CHECKPOINTED))
    got, _ = sa.simulate(tmp_path)
    assert "resumed" in sa.failed(got)
