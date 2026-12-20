"""The queue scheduler gives a deploy the whole machine before it starts, within a bound; the runner reads no store while one runs. #1795, #1787, #2455."""
from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
import threading
import time
import types

import pytest
from test_deploy_1506 import (_claim, _deploys, _Done, _git, _inline, _queue, _schema, _tables, alerts,  # noqa: F401 - fixtures
                              posix, world)

from harness import deploy, deploy_switch, paths
from harness import memory_store as ms
from harness import workqueue as wq
from harness import job_procs, job_state as js, queue_pause

MIGRATE = """import os, sqlite3, sys
with open(os.environ["DEPLOY_LOG"], "a") as log:
    log.write(f"migrate paused={os.path.exists(sys.argv[3])}\\n")
c = sqlite3.connect(sys.argv[1])
c.execute("CREATE TABLE planted_by_migration (x)")
c.execute("UPDATE meta SET value = ? WHERE key = 'schema'", (sys.argv[2],))
c.commit()
"""
NEXT = {"harness/memory_store/schema.py": f"SCHEMA_VERSION = {ms.SCHEMA_VERSION + 1}\n"}


def _steps(world):
    return dataclasses.replace(world["steps"], migrate=[sys.executable, "-c", MIGRATE, str(ms.db_path()),
                                                        str(ms.SCHEMA_VERSION + 1), str(queue_pause._pause_flag())])


def _old_job():
    """A job of the serving release running here, its process alive and leading its own group."""
    job = wq.add([sys.executable, "-c", "pass"], title="old release job", cwd=str(paths.home()))
    assert wq._claim(job, wq.log_dir() / f"{job['id']}.log")
    proc = wq.spawn_group([sys.executable, "-c", "import time; time.sleep(120)"], None, subprocess.DEVNULL, None)
    job_procs._pid_file(job["id"]).write_text(str(proc.pid), encoding="utf-8")
    return job, proc


def _end(proc) -> None:
    proc.kill()
    proc.wait(timeout=10)


def _run(job, world, sleep):
    def popen(argv, cwd=None, stdout=None, stderr=None, env=None):
        return _Done(deploy.run(argv[-1], job["id"], link=world["link"], steps=_steps(world), spawn=_inline,
                                sleep=sleep))
    return wq.run_one(job, popen=popen)


def _deploy_job(sha="d" * 40) -> dict:
    return wq.add(["soh", "deploy", "run", sha], title="deploy", cwd=str(paths.home()), kind=deploy.KIND, output=sha,
                  priority=deploy.PRIORITY)


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/queue_pause.py:stop_running")
@pytest.mark.sqlite_store
@posix
def test_the_scheduler_stops_a_batch_job_running_here_before_it_starts_a_deploy_and_the_job_waits_to_resume(alerts):
    other, proc = _old_job()
    job = _deploy_job()
    try:
        assert queue_pause.claim_for_deploy(job, {}, 1000.0) is False, "it holds the machine until the stop is seen"
        assert proc.wait(timeout=30) is not None, "the batch job was stopped, not waited for"
        assert queue_pause.claim_for_deploy(job, {}, 1001.0) is True, "nothing else holds the machine now"
    finally:
        if proc.poll() is None:
            _end(proc)
    assert "argv" in json.loads(job_procs._stop_flag(other["id"]).read_text(encoding="utf-8")), "stopped to resume after"
    assert wq.get(other["id"])["state"] == wq.PENDING and wq.get(job["id"])["state"] == wq.PENDING and not alerts


@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("owner_paused", [False, True])
def test_a_client_job_that_never_ends_fails_the_deploy_not_quiesced_before_it_starts(monkeypatch, alerts, owner_paused):
    monkeypatch.setattr(deploy, "QUIESCE_TIMEOUT_S", 100.0)
    if owner_paused:
        wq.pause("owner")
    other, proc = _old_job()
    with wq._store() as c:
        c.execute("UPDATE jobs SET requested_by = 'mcp' WHERE id = ?", (int(other["id"]),))
        c.commit()
    job = _deploy_job()
    try:
        assert queue_pause.claim_for_deploy(job, {}, 1000.0) is False
        assert queue_pause.claim_for_deploy(job, {}, 1099.0) is False and wq.get(job["id"])["state"] == wq.PENDING, "within the bound it waits"
        assert proc.poll() is None, "a job a client waits on is waited for, never stopped"
        assert queue_pause.claim_for_deploy(job, {}, 1100.0) is False
    finally:
        _end(proc)
    got = wq.get(job["id"])
    assert (got["state"], got["reason"]) == (wq.FAILED, js.NOT_QUIESCED)
    assert str(got["note"]).startswith(f"{deploy.NOT_QUIESCED}: job {wq.label(other['id'])} ") and "store is untouched" in got["note"]
    assert len(alerts) == 1 and "failed before the switch" in alerts[0]
    assert wq.paused() == owner_paused and not queue_pause._claim_flag().exists()


@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("client", [False, True])
def test_the_scheduler_starts_a_pending_deploy_only_once_nothing_else_holds_the_machine(monkeypatch, alerts, client):
    monkeypatch.setattr(deploy, "blocked", lambda: "")
    other, proc = _old_job()
    if client:
        with wq._store() as c:
            c.execute("UPDATE jobs SET requested_by = 'mcp' WHERE id = ?", (int(other["id"]),))
            c.commit()
    job = _deploy_job()
    try:
        assert wq._startable({}, time.time()) is None, "the deploy waits while another job holds the machine"
        assert (proc.poll() is None) == client, "a batch job is stopped for it, a client's job is waited on"
        if not client:
            proc.wait(timeout=30)
            got = wq._startable({}, time.time())
            assert got is not None and got[0]["id"] == job["id"] and got[1] == wq.DEPLOY
    finally:
        if proc.poll() is None:
            _end(proc)


@pytest.mark.sqlite_store
@posix
def test_a_running_batch_job_and_a_pending_deploy_start_in_the_queues_order_with_no_deploy_turn(monkeypatch):
    starts = []

    def popen(argv, **kw):
        starts.append(argv[-1] if argv[:3] == ["soh", "deploy", "run"] else "batch")
        return types.SimpleNamespace(returncode=0)

    assert not hasattr(queue_pause, "deploy_turn"), "the deploy has no turn path of its own beside the queue"
    wq.add([sys.executable, "-c", "pass"], title="batch", cwd=str(paths.home()))
    deploy_job = _deploy_job("e" * 40)
    monkeypatch.setattr(deploy, "blocked", lambda: "")
    wq.run_pending(popen=popen, clock=time.time, watch=0.02)
    assert starts == ["e" * 40, "batch"], "the deploy, first in the queue's order, starts first and the batch job after it"
    assert wq.get(deploy_job["id"])["state"] in (wq.DONE, wq.FAILED)


@pytest.mark.sqlite_store
@posix
def test_a_deploy_with_no_migration_does_not_wait_on_a_running_job(world):
    job = _queue(world, {"f": "two\n"})
    other, proc = _old_job()
    try:
        _run(job, world, lambda s: pytest.fail("a deploy that migrates nothing waited"))
    finally:
        _end(proc)
    assert [d["outcome"] for d in wq.settle_deploys()] == [deploy.DEPLOYED]
    assert not wq.paused()


def test_the_runner_reads_no_store_while_a_deploy_runs_in_it(monkeypatch):
    live = threading.Event()
    calls = []
    real = wq._startable
    monkeypatch.setattr(queue_pause, "upkeep", lambda now: calls.append(("turn", live.is_set())))
    monkeypatch.setattr(queue_pause, "preempt_turn", lambda now: calls.append(("preempt", live.is_set())))
    monkeypatch.setattr(wq, "_startable", lambda *a: calls.append(("start", live.is_set())) or real(*a))

    def popen(argv, **kw):
        live.set()
        time.sleep(0.5)
        live.clear()
        return types.SimpleNamespace(returncode=1)

    wq.add(["soh", "deploy", "run", "abc"], title="deploy abc", cwd=str(paths.home()), kind=deploy.KIND,
           output="abc", priority=deploy.PRIORITY)
    wq.run_pending(popen=popen, clock=time.time, watch=0.02)
    assert ("start", False) in calls
    assert not [c for c in calls if c[1]], "the runner polled the store while the deploy ran"
