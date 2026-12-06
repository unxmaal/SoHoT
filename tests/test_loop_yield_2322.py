"""A due deploy gives the discover loop LOOP_YIELD_S to yield at its next checkpoint, then stops it as before. #2322."""
import os
import signal
import time

import pytest

from harness import memory_store as ms
from harness import contention, deploy, heartbeat, paths, queue_pause, workqueue as wq
from harness.commands import loop as loop_cmd
from tests.test_deploy_hold_1675 import _leads, loop_beat  # noqa: F401 - fixtures
from tests.test_deploy_wait_1672 import _deploy
from tests.test_limit_cuts_1087_harness_tz import _cuts
from tests.test_serving_queue_2339 import gate  # noqa: F401 - fixture

pytestmark = pytest.mark.skipif(not hasattr(signal, "SIGUSR1"), reason="SIGUSR1 is POSIX")


def _ask(now: float) -> list[str]:
    return queue_pause.preempt_for_deploy(now, evals=lambda pid: [], signal_=signal.SIGUSR1)


def test_a_due_deploy_waits_for_the_loop_to_yield_and_starts_once_it_has(gate, loop_beat):
    loop_cmd._beat("screen")
    job = _deploy(time.time())
    now = time.time()
    assert "discover loop" in queue_pause.loop_wait(now), "asked or not, the deploy waits for the loop"
    assert _ask(now)[0].startswith(f"discover loop {os.getpid()} asked to yield")
    assert queue_pause.loop_wait(now + 60).startswith("waiting up to 14 min for the discover loop")
    assert wq._startable({}, now + 60) is None
    conn = ms.connect()
    try:
        assert "discover loop" in deploy.wait(conn, now + 60)["why"]
    finally:
        conn.close()
    with pytest.raises(loop_cmd.DeployDue):
        loop_cmd._beat("screen")
    heartbeat.pause("screen", "yielded")
    heartbeat.finish(loop_cmd.YIELDED)
    assert queue_pause.loop_wait(now + 61) == ""
    assert wq._startable({}, now + 61)[0]["id"] == job["id"]


def test_past_the_bound_the_deploy_starts_with_the_loop_still_running_and_one_cut_is_recorded(gate, loop_beat):
    job = _deploy(time.time())
    now = time.time()
    _ask(now)
    assert wq._startable({}, now + contention.LOOP_YIELD_S - 1) is None
    late = now + contention.LOOP_YIELD_S
    said = _ask(late)
    assert any("did not yield" in s for s in said)
    assert _cuts() == [("loop_yield_wait", None, 1)]
    assert queue_pause.loop_wait(late) == ""
    assert wq._startable({}, late)[0]["id"] == job["id"]
    _ask(late + 30)
    assert len(_cuts()) == 1, "recorded once"


def test_a_loop_that_does_not_offer_to_yield_never_holds_the_deploy(gate, monkeypatch):
    heartbeat.start(total=loop_cmd.LOOP_TOTAL)
    monkeypatch.setattr("harness.sweep_guard.running", lambda root, **kw: [
        {"what": "discover loop", "pid": os.getpid(), "started": None, "commit": "", "command": "discover --loop"}])
    job = _deploy(time.time())
    assert queue_pause.loop_wait(time.time()) == ""
    assert wq._startable({}, time.time())[0]["id"] == job["id"]


def test_no_loop_no_wait(gate):
    assert queue_pause.loop_wait(time.time()) == ""


def test_a_new_deploy_asks_the_loop_afresh(gate, loop_beat):
    job = _deploy(time.time())
    now = time.time()
    _ask(now)
    assert (wq.root() / "loop-yield").exists()
    wq.cancel(job["id"])
    assert _ask(now + 5) == [] and not (wq.root() / "loop-yield").exists()
    _deploy(now + 5)
    assert _ask(now + 10)[0].startswith("discover loop")


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/queue_pause.py:_loop_asked:except")
@pytest.mark.parametrize("text", ["", "garbage", "123"])
def test_a_flag_that_cannot_be_read_does_not_hold_the_deploy_while_a_missing_one_does(gate, loop_beat, text):
    job = _deploy(time.time())
    now = time.time()
    assert queue_pause.loop_wait(now) != "", "no flag: not asked yet, so the deploy waits"
    (wq.root() / "loop-yield").write_text(text, encoding="utf-8")
    assert queue_pause.loop_wait(now) == ""
    assert wq._startable({}, now)[0]["id"] == job["id"]
