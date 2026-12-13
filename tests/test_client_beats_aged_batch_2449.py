"""A job a client waits on starts ahead of batch work however long that has waited, and the probe's failure names the job it yielded to (#2449)."""
import os
import time

import pytest

from harness import contention, job_procs, paths, pressure, queue_pause, serving_probe, workqueue as wq
from tests.test_deploy_wait_1672 import _kills, _measuring, _running


@pytest.fixture(autouse=True)
def _leads(monkeypatch):
    monkeypatch.setattr(job_procs, "_leads", lambda pid, started="": True)
    monkeypatch.setattr(wq, "_contended", wq._contended.real)
    monkeypatch.setattr("harness.sweep_guard.running", lambda root, **kw: [])
    monkeypatch.setattr(pressure, "sample", lambda: pressure.Pressure(level=pressure.NORMAL))


def _aged(job: dict, hours: float) -> dict:
    from harness import memory_store as ms
    conn = ms.connect()
    conn.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (time.time() - hours * 3600, int(job["id"])))
    conn.commit()
    conn.close()
    return wq.get(job["id"])


def test_an_aged_batch_fill_does_not_outrank_a_pending_client_image_job(monkeypatch):
    fill = _aged(wq.add(["true"], title="fill video", requested_by="incumbent-fill", priority=-10, cwd=str(paths.home())), 200)
    image = wq.add(["true"], title="image", requested_by="mcp", priority=10, cwd=str(paths.home()))
    assert wq.effective(fill) > wq.effective(image), "the fill has aged past the client's priority"
    assert [j["id"] for j in wq.pending()][0] == image["id"]
    assert wq._startable({}, time.time())[0]["id"] == image["id"]


def test_a_stopped_fill_video_job_yields_the_gpu_to_the_client_image_job_and_the_probe_names_it(monkeypatch):
    _kills(monkeypatch)
    fill = _running(_aged(_measuring("fill video: h3 on 32 unmeasured holdout cases"), 200))
    started = time.time() - 600
    from harness import memory_store as ms
    conn = ms.connect()
    conn.execute("UPDATE jobs SET started_at = ?, requested_by = 'incumbent-fill', priority = -10 WHERE id = ?", (started, int(fill["id"])))
    conn.commit()
    conn.close()
    image = wq.add(["true"], title="image", requested_by="mcp", priority=10, cwd=str(paths.home()))
    now = time.time()
    queue_pause.preempt_for_serving(now, evals=lambda pid: [111], signal_=10)
    stopped = []
    said = queue_pause.preempt_for_serving(now + contention.SERVING_YIELD_S + 1, evals=lambda pid: [111], signal_=10,
                                           stop=lambda pid, grace: stopped.append(pid) or "stopped", tree=lambda pid: [(pid, "evals.run")])
    assert stopped == [os.getpid()] and said
    assert wq.get(fill["id"])["state"] == wq.PENDING
    assert wq._startable({}, now)[0]["id"] == image["id"], "the client job, not the aged fill, takes the freed gpu"
    row = {"lane": "image", "at": now - 300, "seconds": 900.0, "ok": False, "reason": "timeout"}
    last = serving_probe.report([row], now, lambda r: wq.running_between(r["at"], r["at"] + r["seconds"]))["image"]["last_failure"]
    assert [j["id"] for j in last["jobs"]] == [fill["id"]]
