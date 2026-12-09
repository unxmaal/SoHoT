"""A job that ended its run and waits again is still the job that ran then; claiming it again makes it running, not finished (#2410)."""
from __future__ import annotations

import time

import pytest

from harness import job_settle, queue_pause
from harness import job_state as js
from harness import memory_store as ms
from harness import workqueue as wq

ENDED = [
    pytest.param(lambda c, job: job_settle._next_item(c, job, ["true"]), id="next-item"),
    pytest.param(lambda c, job: job_settle._repend(c, job, js.CONTENTION_PAUSE), id="contention-pause"),
    pytest.param(lambda c, job: queue_pause._repend_stopped(c, job), id="deploy-stop"),
]


def _ran(conn, started: float, finished: float) -> dict:
    job = wq.add(["true"], title="fill video", conn=conn)
    assert js.move(conn, job["id"], wq.PENDING, wq.RUNNING, js.CLAIMED, started_at=started, machine_id=ms.machine_row(conn))
    conn.commit()
    job = wq.get(job["id"], conn=conn)
    job["finished"] = time.strftime(wq._STAMP, time.localtime(finished))
    return job


@pytest.mark.parametrize("end", ENDED)
def test_a_job_that_ended_its_run_and_waits_again_is_named_for_the_time_it_ran(end):
    t0 = time.time() - 3600
    conn = ms.connect()
    try:
        job = _ran(conn, t0, t0 + 1200)
        assert end(conn, job)
        assert wq.get(job["id"], conn=conn)["state"] == wq.PENDING
        named = [j["id"] for j in wq.running_between(t0 + 300, t0 + 480, conn=conn)]
        after = [j["id"] for j in wq.running_between(t0 + 1500, t0 + 1700, conn=conn)]
    finally:
        conn.close()
    assert named == [job["id"]] and after == []


def test_a_job_claimed_again_is_running_not_finished_at_its_last_run_s_end():
    t0 = time.time() - 3600
    conn = ms.connect()
    try:
        job = _ran(conn, t0, t0 + 1200)
        assert job_settle._next_item(conn, job, ["true"])
    finally:
        conn.close()
    again = wq.get(job["id"])
    assert wq._claim(again, wq.log_dir() / f"{job['id']}.log")
    got = wq.get(job["id"])
    assert got["state"] == wq.RUNNING and got["finished"] == ""
    assert [j["id"] for j in wq.running_between(time.time() - 5, time.time())] == [job["id"]]
