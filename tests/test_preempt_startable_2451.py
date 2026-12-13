"""A batch measurement is stopped for a waiting client job only when that job would start on what it frees; otherwise one reason is noted and it runs on. #2451."""
import os
import time

import pytest

from harness import admission, contention, item_lease, job_procs, paths, pressure, queue_pause, workqueue as wq
from harness import memory_store as ms
from tests.test_deploy_wait_1672 import _kills, _measuring, _running
from tests.test_limit_cuts_1087_harness_tz import _cuts


@pytest.fixture(autouse=True)
def _gate(monkeypatch):
    monkeypatch.setattr(job_procs, "_leads", lambda pid, started="": True)
    monkeypatch.setattr(wq, "_contended", wq._contended.real)
    monkeypatch.setattr("harness.sweep_guard.running", lambda root, **kw: [])
    monkeypatch.setattr(pressure, "sample", lambda: pressure.Pressure(level=pressure.NORMAL))


def _image() -> dict:
    return wq.add(["true"], title="image", requested_by="mcp", priority=10, cwd=str(paths.home()))


def _room(monkeypatch, room: float):
    """Memory admits the need only when `room` (plus what the stopped job frees) covers it."""
    monkeypatch.setattr(admission, "need", lambda job, resident=None: admission.Need(40.0, priced=[("big", 40.0)]))
    monkeypatch.setattr(admission, "never", lambda n: "")
    seen = []

    def admit(n, held, sample=None, freed_gb=0.0):
        seen.append(freed_gb)
        return (room + freed_gb >= n.gb, f"needs {n.gb:.1f} GiB but {room + freed_gb:.1f} GiB is admissible")
    monkeypatch.setattr(admission, "admit", admit)
    return seen


def _lease(job: dict, gb: float) -> None:
    conn = ms.connect()
    held = item_lease.of_job(conn, job["id"]) or item_lease.take(conn, "gpu", "m", job_id=job["id"])
    assert held, "the running job holds a lease"
    item_lease.beat(conn, held["id"], mem_gb=gb)
    conn.close()


def _late():
    return time.time() + contention.SERVING_YIELD_S + 1


def test_a_client_job_memory_refuses_does_not_stop_the_batch_job_that_cannot_free_enough(monkeypatch):
    killed = _kills(monkeypatch)
    job = _running(_measuring())
    image = _image()
    _room(monkeypatch, 5.0)
    stopped = []
    first = queue_pause.preempt_for_serving(_late(), evals=lambda pid: [111], signal_=10,
                                            stop=lambda pid, grace: stopped.append(pid) or "stopped", tree=lambda pid: [(pid, "x")])
    again = queue_pause.preempt_for_serving(_late() + 3, evals=lambda pid: [111], signal_=10,
                                            stop=lambda pid, grace: stopped.append(pid) or "stopped", tree=lambda pid: [(pid, "x")])
    assert stopped == [] and killed == [] and _cuts() == []
    assert wq.get(job["id"])["state"] == wq.RUNNING
    assert len(first) == 1 and "waits for memory" in first[0] and str(job["id"]) in first[0]
    assert again == [], "the reason is recorded once, not each turn"
    assert wq.get(image["id"])["note"].startswith("waits for memory: needs 40.0 GiB")


def test_a_client_job_that_fits_on_what_the_batch_job_frees_still_stops_it(monkeypatch):
    _kills(monkeypatch)
    job = _running(_measuring())
    image = _image()
    _lease(job, 38.0)
    seen = _room(monkeypatch, 5.0)
    stopped = []
    said = queue_pause.preempt_for_serving(_late(), evals=lambda pid: [111], signal_=10,
                                           stop=lambda pid, grace: stopped.append(pid) or "stopped", tree=lambda pid: [(pid, "x")])
    assert seen and seen[-1] == 38.0, "the stopped job's lease is counted as freed"
    assert stopped == [os.getpid()] and said
    assert wq.get(job["id"])["state"] == wq.PENDING
    assert wq.get(image["id"])["state"] == wq.PENDING


def test_a_startable_client_job_behind_a_refused_one_still_preempts(monkeypatch):
    _kills(monkeypatch)
    job = _running(_measuring())
    refused, startable = _image(), _image()
    monkeypatch.setattr(admission, "need", lambda j, resident=None: admission.Need(40.0 if j["id"] == refused["id"] else 0.0, priced=[("big", 40.0)]))
    monkeypatch.setattr(admission, "never", lambda n: "")
    monkeypatch.setattr(admission, "admit", lambda n, held, sample=None, freed_gb=0.0: (n.gb == 0.0, "needs 40.0 GiB but 1.0 GiB is admissible"))
    stopped = []
    queue_pause.preempt_for_serving(_late(), evals=lambda pid: [111], signal_=10,
                                    stop=lambda pid, grace: stopped.append(pid) or "stopped", tree=lambda pid: [(pid, "x")])
    assert stopped == [os.getpid()] and wq.get(job["id"])["state"] == wq.PENDING
