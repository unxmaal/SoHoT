"""The serving probe's queued job is smoke, not a client's: it preempts nothing and passes no held deploy; a yield to a client has its own note. #2322."""
import time

import pytest

from evals import watch
from harness import contention, job_procs, job_state as js, paths, purpose, queue_pause, workqueue as wq
from tests.test_deploy_wait_1672 import _deploy, _kills, _measuring, _running
from tests.test_job_state_1728 import _exits
from tests.test_limit_cuts_1087_harness_tz import _cuts
from tests.test_serving_queue_2339 import _image, _leads, _served, gate  # noqa: F401 - fixtures

mcp_server = pytest.importorskip("harness.mcp_server", reason="needs the `mcp` group: uv run --group mcp pytest")


def _probe() -> dict:
    return wq.add(["true"], title="image", requested_by=contention.PROBE, priority=10, cwd=str(paths.home()))


def test_an_image_the_probe_asks_for_is_queued_as_the_probe_and_a_client_s_as_mcp():
    with purpose.using(purpose.SMOKE):
        probe = mcp_server.image("a fox", width=64, height=64)
    client = mcp_server.image("a fox", width=64, height=64)
    assert wq.get(probe.job)["requested_by"] == contention.PROBE
    assert wq.get(client.job)["requested_by"] == "mcp"
    assert contention.batch(wq.get(probe.job)) and not contention.batch(wq.get(client.job))


def test_the_probe_s_job_does_not_ask_a_running_measurement_to_yield_but_a_client_s_does(gate, monkeypatch):
    killed = _kills(monkeypatch)
    job = _running(_measuring())
    probe = _probe()
    late = time.time() + contention.SERVING_YIELD_S + 1
    assert queue_pause.preempt_for_serving(late, evals=lambda pid: [111], signal_=10) == [] and killed == []
    assert wq.get(job["id"])["state"] == wq.RUNNING and _cuts() == []
    wq.cancel(probe["id"])
    _image()
    assert queue_pause.preempt_for_serving(time.time(), evals=lambda pid: [111], signal_=10) != [] and killed == [(111, 10)]


def test_the_probe_s_job_waits_behind_a_held_deploy_and_a_client_s_passes_it(gate):
    now = time.time()
    _served(now - 60)
    deploy = _deploy(now - 60)
    probe = _probe()
    assert wq._startable({}, now) is None, "the held deploy keeps the probe's job back like batch work"
    client = _image()
    assert wq._startable({}, now)[0]["id"] == client["id"]
    wq.cancel(client["id"])
    wq.cancel(deploy["id"])


def test_with_nothing_ahead_the_probe_s_job_starts(gate):
    probe = _probe()
    assert wq._startable({}, time.time())[0]["id"] == probe["id"]


@pytest.mark.parametrize("asked,note,reason", [
    (job_procs._serving_flag, "paused for a client's waiting job at ", js.SERVING_PAUSE),
    (job_procs._deploy_flag, "paused for a deploy at ", js.DEPLOY_PAUSE),
])
def test_a_measurement_paused_for_a_client_says_so_not_a_deploy(asked, note, reason, monkeypatch):
    from harness import runs
    monkeypatch.setattr(runs, "for_job", lambda c, i: None)
    job = wq.add(["uv", "run", "python", "-m", "evals.run", "--modality", "code"], title="eval", cwd=str(paths.home()))
    flag = {js.SERVING_FLAG if asked is job_procs._serving_flag else js.DEPLOY_FLAG}
    wq.run_one(wq.get(job["id"]), popen=_exits(watch.PAUSED, *flag))
    got = wq.get(job["id"])
    assert (got["state"], got["reason"]) == (js.PENDING, reason) and got["note"].startswith(note)


def test_a_job_asked_by_both_a_client_and_a_deploy_reads_as_the_deploy(monkeypatch):
    from harness import runs
    monkeypatch.setattr(runs, "for_job", lambda c, i: None)
    job = wq.add(["uv", "run", "python", "-m", "evals.run", "--modality", "code"], title="eval", cwd=str(paths.home()))
    wq.run_one(wq.get(job["id"]), popen=_exits(watch.PAUSED, js.SERVING_FLAG, js.DEPLOY_FLAG))
    assert wq.get(job["id"])["reason"] == js.DEPLOY_PAUSE


def test_the_yield_to_a_client_flags_serving_and_the_job_does_not_queue_its_own_continuation(gate, monkeypatch):
    _kills(monkeypatch)
    job = _running(_measuring())
    _image()
    queue_pause.preempt_for_serving(time.time(), evals=lambda pid: [111], signal_=10)
    assert job_procs._serving_flag(job["id"]).exists() and not job_procs._deploy_flag(job["id"]).exists()
    assert queue_pause.paused_for_deploy({wq.JOB_ENV: str(job["id"])}), "the eval reads it as asked to yield, as for a deploy"
