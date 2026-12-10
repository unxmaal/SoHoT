"""A job a client waits on is never queued behind work it should pass: a deploy held for idle lanes, a running batch measurement. #2339."""
import os
import time

import pytest

from harness import contention, job_procs, paths, pressure, queue_pause, workqueue as wq
from harness import memory_store as ms
from tests.test_deploy_wait_1672 import _kills, _measuring, _running
from tests.test_limit_cuts_1087_harness_tz import _cuts


@pytest.fixture(autouse=True)
def _leads(monkeypatch):
    """This process stands in for a job's process, which as a real job's would lead its own group."""
    monkeypatch.setattr(job_procs, "_leads", lambda pid, started="": True)


@pytest.fixture
def gate(monkeypatch):
    """The real contention check, memory pressure normal, no sweep running."""
    monkeypatch.setattr(wq, "_contended", wq._contended.real)
    monkeypatch.setattr("harness.sweep_guard.running", lambda root, **kw: [])
    monkeypatch.setattr(pressure, "sample", lambda: pressure.Pressure(level=pressure.NORMAL))


def _served(at: float) -> None:
    conn = ms.connect()
    conn.execute("INSERT INTO gateway_requests (at, alias, purpose, total_s) VALUES (?, 'sohot-decide', 'unknown', 1.0)", (at,))
    conn.commit()
    conn.close()


def _image() -> dict:
    return wq.add(["true"], title="image", requested_by="mcp", priority=10, cwd=str(paths.home()))


def test_a_deploy_held_for_idle_lanes_does_not_hold_back_a_job_a_client_waits_on(gate):
    now = time.time()
    _served(now - 60)
    deploy = wq.add(["true"], title="deploy x", kind=wq.DEPLOY, priority=1000, cwd=".")
    batch = wq.add(["true"], title="batch", cwd=str(paths.home()))
    image = _image()
    assert wq._startable({}, now)[0]["id"] == image["id"], "the held deploy waits on client traffic; this job is it"
    wq.cancel(image["id"])
    assert wq._startable({}, now) is None, "batch work still waits behind the held deploy"
    wq.cancel(batch["id"])
    assert wq._startable({}, now - 60 + contention.IDLE_S + 2)[0]["id"] == deploy["id"]


def test_a_waiting_client_job_asks_a_running_batch_measurement_to_pause_then_stops_it(gate, monkeypatch):
    killed = _kills(monkeypatch)
    job = _running(_measuring())
    image = _image()
    now = time.time()
    said = queue_pause.preempt_for_serving(now, evals=lambda pid: [111], signal_=10)
    assert killed == [(111, 10)] and said == [f"job {job['id']}: eval 111 asked to pause at its next case for a client's waiting job"]
    assert wq.get(job["id"])["state"] == wq.RUNNING and _cuts() == [], "inside its bound the job is only asked"
    stopped = []
    said = queue_pause.preempt_for_serving(now + contention.SERVING_YIELD_S + 1, evals=lambda pid: [111], signal_=10,
                                           stop=lambda pid, grace: stopped.append(pid) or "stopped", tree=lambda pid: [(pid, "evals.run")])
    assert stopped == [os.getpid()] and said == [f"job {job['id']} stopped for a client's waiting job (stopped); it resumes after it"]
    got = wq.get(job["id"])
    assert got["state"] == wq.PENDING and got["note"].startswith("stopped for a client's waiting job at ")
    assert _cuts() == [("serving_yield", None, 1)]
    assert wq._startable({}, now)[0]["id"] == image["id"], "the stopped job queues behind the client's"


@pytest.mark.parametrize("why", ["no client job", "a client job running", "queue paused", "not a measurement", "not on the gpu"])
def test_nothing_yields_unless_a_client_job_waits_on_a_running_batch_measurement(gate, monkeypatch, why):
    killed = _kills(monkeypatch)
    if why == "not a measurement":
        _running(wq.add(["true"], title="fetch", cwd=str(paths.home())))
    elif why == "not on the gpu":
        _running(wq.add(["uv", "run", "python", "-m", "evals.run", "--modality", "code"], title="cloud", cwd=str(paths.home()),
                        resource="network"))
    elif why == "a client job running":
        _running(_image())
    else:
        _running(_measuring())
    if why == "no client job":
        wq.add(["true"], title="more batch", cwd=str(paths.home()))
    elif why == "a client job running":
        wq.add(["true"], title="more", requested_by="mcp", cwd=str(paths.home()))
    else:
        _image()
    if why == "queue paused":
        queue_pause.pause("owner")
    late = time.time() + contention.SERVING_YIELD_S + 1
    assert queue_pause.preempt_for_serving(late, evals=lambda pid: [111], signal_=10) == [] and killed == []
    assert not any(job_procs._deploy_flag(j["id"]).exists() for j in wq.jobs())


def test_a_failing_yield_never_stops_the_worker_turn(monkeypatch, capsys):
    def boom(now=None):
        raise RuntimeError("store gone")
    monkeypatch.setattr(queue_pause, "preempt_for_serving", boom)
    monkeypatch.setattr(queue_pause, "preempt_for_deploy", lambda now=None: [])
    monkeypatch.setattr(queue_pause, "watch_deploys", lambda now=None: None)
    wq.deploy_turn(7.0)
    assert "yielding to a client's waiting job failed: store gone" in capsys.readouterr().out
