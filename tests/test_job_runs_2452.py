"""A job that ran, was stopped and restarted after a probe failure is still the job that held the GPU then (#2452)."""
from __future__ import annotations

import time

import pytest

from harness import job_settle, queue_pause, serving_probe
from harness import job_state as js
from harness import memory_store as ms
from harness import workqueue as wq

STOPS = [
    pytest.param(lambda c, job: queue_pause._repend_stopped(c, job), id="deploy-stop"),
    pytest.param(lambda c, job: job_settle._next_item(c, job, ["true"]), id="next-item"),
]


def _run(conn, job: dict, started: float, finished: float, end) -> None:
    assert js.move(conn, job["id"], wq.PENDING, wq.RUNNING, js.CLAIMED, started_at=started, finished_at=None, machine_id=ms.machine_row(conn))
    conn.commit()
    ran = wq.get(job["id"], conn=conn)
    ran["finished"] = time.strftime(wq._STAMP, time.localtime(finished))
    assert end(conn, ran)
    conn.commit()


def _failure_names(at: float, seconds: float = 120.0) -> list:
    row = {"lane": "image", "at": at, "seconds": seconds, "ok": False, "reason": "timeout"}
    last = serving_probe.report([row], at + seconds, lambda r: wq.running_between(r["at"], r["at"] + r["seconds"]))["image"]["last_failure"]
    return [j["id"] for j in last["jobs"]]


@pytest.mark.parametrize("end", STOPS)
def test_a_failure_during_a_run_names_the_job_after_it_restarts(end):
    t0 = time.time() - 7200
    conn = ms.connect()
    try:
        job = wq.add(["true"], title="fill video", conn=conn)
        _run(conn, job, t0, t0 + 600, end)
        assert wq.get(job["id"], conn=conn)["state"] == wq.PENDING
        assert js.move(conn, job["id"], wq.PENDING, wq.RUNNING, js.CLAIMED, started_at=t0 + 3000, finished_at=None, machine_id=ms.machine_row(conn))
        conn.commit()
    finally:
        conn.close()
    assert _failure_names(t0 + 300) == [job["id"]], "the failure fell inside its first run"
    assert _failure_names(t0 + 3100) == [job["id"]], "and the second run still names it"


@pytest.mark.parametrize("end", STOPS)
def test_a_failure_between_two_runs_names_no_job(end):
    t0 = time.time() - 7200
    conn = ms.connect()
    try:
        job = wq.add(["true"], title="fill video", conn=conn)
        _run(conn, job, t0, t0 + 600, end)
        assert js.move(conn, job["id"], wq.PENDING, wq.RUNNING, js.CLAIMED, started_at=t0 + 3000, finished_at=None, machine_id=ms.machine_row(conn))
        conn.commit()
    finally:
        conn.close()
    assert _failure_names(t0 + 1500) == []


def test_a_job_restarted_twice_is_named_once_and_each_run_is_recorded():
    t0 = time.time() - 7200
    conn = ms.connect()
    try:
        job = wq.add(["true"], title="fill video", conn=conn)
        stop = lambda c, j: queue_pause._repend_stopped(c, j)  # noqa: E731
        _run(conn, job, t0, t0 + 600, stop)
        _run(conn, job, t0 + 1000, t0 + 1600, stop)
        runs = conn.execute("SELECT started_at, finished_at FROM job_runs WHERE job_id = ? ORDER BY started_at", (int(job["id"]),)).fetchall()
    finally:
        conn.close()
    assert len(runs) == 2
    for (began, ended), (want_began, want_ended) in zip(runs, [(t0, t0 + 600), (t0 + 1000, t0 + 1600)]):
        assert abs(began - want_began) < 1 and abs(ended - want_ended) < 2
    assert [j["id"] for j in wq.running_between(t0, t0 + 2000)] == [job["id"]]


def test_another_machines_job_runs_are_not_named_here():
    t0 = time.time() - 7200
    conn = ms.connect()
    try:
        job = wq.add(["true"], title="fill video", conn=conn)
        _run(conn, job, t0, t0 + 600, lambda c, j: queue_pause._repend_stopped(c, j))
        assert [j["id"] for j in wq.running_between(t0, t0 + 600, conn=conn)] == [job["id"]]
        other = conn.execute("INSERT INTO machines (fingerprint, first_seen, last_seen) VALUES ('other-box', 0, 0)").lastrowid
        conn.execute("UPDATE jobs SET machine_id = ? WHERE id = ?", (other, int(job["id"])))
        conn.commit()
        assert wq.running_between(t0, t0 + 600, conn=conn) == []
    finally:
        conn.close()
