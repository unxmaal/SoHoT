"""A yield to a client has its own pause note, not the deploy's. #2322."""
import pytest

from evals import watch
from harness import job_procs, job_state as js, paths, queue_pause, workqueue as wq
from tests.test_deploy_wait_1672 import _kills, _measuring, _running
from tests.test_job_state_1728 import _exits
from tests.test_serving_queue_2339 import _image, _leads, gate  # noqa: F401 - fixtures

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
    queue_pause.preempt_for_serving(None, evals=lambda pid: [111], signal_=10)
    assert job_procs._serving_flag(job["id"]).exists() and not job_procs._deploy_flag(job["id"]).exists()
    assert queue_pause.paused_for_deploy({wq.JOB_ENV: str(job["id"])}), "the eval reads it as asked to yield, as for a deploy"


def test_an_image_the_probe_asks_for_is_queued_as_a_client_s_so_the_probe_measures_a_client_s_path():
    from harness import purpose
    mcp_server = pytest.importorskip("harness.mcp_server", reason="needs the `mcp` group: uv run --group mcp pytest")
    with purpose.using(purpose.SMOKE):
        job = mcp_server.image("a fox", width=64, height=64)
    assert wq.get(job.job)["requested_by"] == "mcp"
