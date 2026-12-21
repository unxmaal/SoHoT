"""A hostile eval at critical memory pressure holding the GPU does not hold up serving's deploy, and it is the one stopped. #2322."""
import subprocess
import sys
import time

import pytest

from harness import contention, deploy, job_procs, pressure, workqueue as wq
from harness import memory_store as ms
from harness import watchdog as wd
from tests.test_deploy_1506 import posix, world  # noqa: F401 - world is a fixture
from tests.test_deploy_wait_1672 import _deploy, _gpu, _leads, warn  # noqa: F401 - fixtures
from tests.test_sustained_warn_1482 import WARN, Hands, Repo
from tests.test_watchdog import NIGHT, Pressure

CRITICAL = pressure.Pressure(level=pressure.CRITICAL)
CRITICAL_NOW = Pressure(level=4, alarming=True, swapouts=0)


class Recording(Hands):
    """Records what the watchdog does and signals nothing: a test never stops a real process group."""

    def stop(self, f):
        self.done.append((f.criterion, wd.STOP))
        return wd.Said("recorded, not signalled")


@pytest.fixture(scope="module")
def _left_over():
    """A process an earlier test left under this worker, older than any test here: the deploy must not mistake it for the eval's. #2543."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    time.sleep(2.5)
    yield child
    child.kill()
    child.wait()


@pytest.fixture
def hostile(_left_over):
    """A running eval job that holds the gpu class; a process this test started stands in for it, not the worker. #2543."""
    job = _gpu()
    assert wq._claim(job, wq.log_dir() / f"{job['id']}.log")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True)
    job_procs._pid_file(job["id"]).write_text(str(child.pid), encoding="utf-8")
    yield job
    child.kill()
    child.wait()


@posix
@pytest.mark.sqlite_store
def test_a_deploy_starts_beside_a_hostile_eval_at_critical_pressure(warn, hostile, monkeypatch):
    warn["p"] = CRITICAL
    job = _deploy(time.time())
    now = time.time()
    ok, why = wq.gate(now=now)
    assert ok, why
    got = wq._startable({object(): (wq.GPU, hostile["id"])}, now)
    assert got is not None and (got[0]["id"], got[1]) == (job["id"], wq.DEPLOY)
    assert deploy.blocked() == "" and deploy.wait(ms.connect(), now)["why"] == ""


@posix
@pytest.mark.sqlite_store
def test_with_no_batch_work_to_blame_a_deploy_starts_at_critical_pressure_at_once(warn):
    warn["p"] = CRITICAL
    _deploy(time.time())
    now = time.time()
    assert contention.batch_work(ms.connect()) == []
    ok, why = wq.gate(now=now)
    assert ok and "only the deploy starts" in why


def test_critical_pressure_pauses_the_eval_at_once_then_stops_it_and_never_gives_back_a_served_model(shown_live, tmp_path):
    conn, hands = ms.connect(), Recording()
    try:
        for i in range(3):
            wd.wake(conn, Repo(tmp_path, CRITICAL_NOW, spare=True), hands, act=True, now=NIGHT + i * 300,
                    say=lambda *_: None)
    finally:
        conn.close()
    assert hands.done == [("memory", wd.PAUSE), ("memory", wd.PAUSE), ("memory", wd.STOP)]
    assert not [d for d in hands.done if d[1] == wd.UNLOAD]


def test_a_sustained_warn_pauses_the_eval_before_it_gives_back_a_served_model(shown_live, tmp_path):
    conn, hands = ms.connect(), Recording()
    try:
        for i in range(5):
            wd.wake(conn, Repo(tmp_path, WARN, spare=True), hands, act=True, now=NIGHT + i * 300, say=lambda *_: None)
    finally:
        conn.close()
    sustained = [a for c, a in hands.done if c == "memory_sustained"]
    assert sustained[:2] == [wd.PAUSE, wd.PAUSE] and wd.UNLOAD not in sustained[:2]
