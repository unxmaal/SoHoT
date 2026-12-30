"""No weekly canary is queued while the owner's benchmarks hold is in force."""
from datetime import datetime

from harness import canary, hold
from harness import memory_store as ms
from harness import workqueue as wq

REAL_TURN = canary.turn
NOW = datetime(2026, 12, 12, 4, 30).timestamp()  # a Saturday


def test_canary_queue_returns_none_when_held():
    hold.hold(ms.connect(), "owner: test", now=NOW)
    assert canary.queue(now=NOW) is None
    assert wq.jobs() == []


def test_canary_turn_queues_nothing_when_held():
    hold.hold(ms.connect(), "owner: test", now=NOW)
    REAL_TURN(NOW)
    assert len(wq.jobs()) == 0


def test_canary_turn_queues_when_not_held():
    REAL_TURN(NOW)
    assert [j["requested_by"] for j in wq.jobs()] == ["canary"]
