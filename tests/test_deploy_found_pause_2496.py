"""#2496: a deploy over a pause someone else holds gives it back, so a disk pause lifts itself; a settled deploy's pause is lifted."""
from __future__ import annotations

import time

import pytest
from test_deploy_1506 import _claim, _inline, _queue, alerts, posix, world  # noqa: F401 - fixtures

from harness import deploy, deploy_switch, monitor, queue_hold, queue_pause

REASON = "monit: system_data space free 20 GB"


@pytest.fixture
def disk(monkeypatch):
    free = {"gib": 20.0}
    monkeypatch.setattr(queue_hold, "free_gib", lambda path: free["gib"])
    return free


def _deploy_over(world, plant) -> str:
    plant()
    found = queue_pause.body()
    job = _claim(_queue(world, {"f": "two\n"}))
    rc = deploy.run(job["output"], job["id"], link=world["link"], steps=world["steps"], spawn=_inline)
    assert rc == deploy.HANDED_OFF
    return found


@pytest.mark.sqlite_store
@posix
def test_a_disk_pause_a_deploy_ran_over_still_lifts_itself(world, disk, alerts):
    found = _deploy_over(world, lambda: monitor.pause_all(REASON))
    assert queue_pause.body() == found and queue_hold.disk_of(found) is not None
    disk["gib"] = monitor.DISK_PAUSE_GIB + monitor.DISK_RESUME_GIB
    monitor.disk_held(time.time())
    assert not queue_pause.paused()


@pytest.mark.sqlite_store
@posix
def test_an_owner_pause_survives_a_deploy_and_disk_room(world, disk, alerts):
    found = _deploy_over(world, lambda: queue_pause.pause("looking at a lane"))
    disk["gib"] = 1000.0
    monitor.disk_held(time.time())
    queue_pause.lift_settled_deploy()
    assert queue_pause.body() == found and queue_hold.deploy_hold(found) is None


def _settled(deploy_id: int, **more) -> None:
    deploy_switch.save(deploy.record_path(deploy_id), {"id": deploy_id, "stage": more.get("outcome", ""), **more})


@pytest.mark.sqlite_store
def test_a_pause_naming_a_settled_deploy_is_lifted(world):
    _settled(7, outcome=deploy.DEPLOYED, finished_at=time.time() - 60, run_pid=2 ** 22 + 7)
    queue_pause.pause("deploy 7 of aaaaaaaaaaaa", deploy=7)
    assert "settled" in queue_pause.lift_settled_deploy()
    assert not queue_pause.paused()


@pytest.mark.sqlite_store
def test_a_dead_deploy_pause_whose_record_has_no_outcome_stays_for_needs_you(world):
    _settled(8, run_pid=2 ** 22 + 7)
    queue_pause.pause("deploy 8 of aaaaaaaaaaaa", deploy=8)
    assert queue_pause.lift_settled_deploy() == "" and queue_pause.paused()


@pytest.mark.sqlite_store
def test_a_deploy_pause_of_another_deploy_than_the_settled_one_stays(world):
    _settled(7, outcome=deploy.DEPLOYED, finished_at=time.time() - 60)
    queue_pause.pause("deploy 9 of aaaaaaaaaaaa", deploy=9)
    assert queue_pause.lift_settled_deploy() == "" and queue_pause.paused()


def test_a_pause_its_owner_set_after_the_deploy_is_not_overwritten(world):
    queue_pause.pause("deploy 5 of aaaaaaaaaaaa", deploy=5)
    rec = {"queue_flag": str(queue_pause._pause_flag()), "queue_was_paused": True, "pause_note": "deploy 5 of aaaaaaaaaaaa",
           "queue_body": "old found body"}
    queue_pause.pause("owner, after the deploy")
    owner = queue_pause.body()
    assert not deploy_switch.return_pause(rec) and queue_pause.body() == owner
