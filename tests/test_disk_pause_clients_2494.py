"""#2494: a monit disk pause holds batch work but lets a client's image job run above a hard floor, and refuses it at once below."""
import sys
import time

import pytest

from tests.test_limit_cuts_1087_harness_tz import _cuts
from harness import disk_clients, job_state as js, monitor, paths, pressure, queue_hold, queue_pause, serving_probe, workqueue as wq

REASON = "monit: system_data space free 24 GB"
NORMAL = lambda: pressure.Pressure(level=pressure.NORMAL)  # noqa: E731
OPEN = lambda: wq.gate(sample=NORMAL)  # noqa: E731


@pytest.fixture
def disk(monkeypatch):
    free = {"gib": monitor.DISK_PAUSE_GIB - 1.0}
    monkeypatch.setattr(queue_hold, "free_gib", lambda path: free["gib"])
    return free


def _run(tmp_path, name: str, **more) -> dict:
    return wq.add([sys.executable, "-c", f"open({str(tmp_path / name)!r}, 'w')"], title=name, cwd=str(paths.home()), **more)


def _image(tmp_path) -> dict:
    return _run(tmp_path, "image", requested_by="mcp", priority=10)


def _measure(tmp_path) -> dict:
    return _run(tmp_path, "measure")


def test_a_client_image_job_runs_under_a_disk_pause_and_a_batch_job_does_not(tmp_path, disk):
    monitor.pause_all(REASON)
    _measure(tmp_path)
    assert not OPEN()[0] and wq._startable({}, time.time()) is None, "a disk pause holds batch work"
    _image(tmp_path)
    ok, why = OPEN()
    assert ok and why.endswith("only a client's job starts") and queue_pause.paused()
    assert wq._startable({}, time.time())[0]["title"] == "image"
    wq.run_pending(gate=OPEN)
    assert (tmp_path / "image").exists() and not (tmp_path / "measure").exists()
    assert [j["state"] for j in wq.jobs() if j["title"] == "measure"] == [wq.PENDING]


def test_a_batch_job_alone_stays_held_by_a_disk_pause(tmp_path, disk):
    monitor.pause_all(REASON)
    _measure(tmp_path)
    assert wq.run_pending(gate=OPEN) == [] and not (tmp_path / "measure").exists()


@pytest.mark.parametrize("pause", [lambda: queue_pause.pause("looking at a lane"), lambda: queue_pause.pause("held", holder=__import__("os").getpid())])
def test_an_owner_or_holder_pause_still_holds_a_client_job(tmp_path, disk, pause):
    disk["gib"] = 1000.0
    pause()
    _image(tmp_path)
    assert not OPEN()[0] and wq.run_pending(gate=OPEN) == [] and not (tmp_path / "image").exists()


def test_a_client_job_is_refused_at_once_under_the_floor_with_a_message_naming_the_disk(tmp_path, disk, monkeypatch):
    monkeypatch.setattr("harness.paused_jobs._alert", lambda line: None)
    monitor.pause_all(REASON)
    disk["gib"] = monitor.DISK_CLIENT_FLOOR_GIB - 1.0
    image, measure = _image(tmp_path), _measure(tmp_path)
    assert not OPEN()[0] and wq._startable({}, time.time()) is None, "under the floor the client job does not start"
    said = disk_clients.refuse_below_floor()
    got, kept = wq.get(image["id"]), wq.get(measure["id"])
    assert len(said) == 1 and (got["state"], got["reason"]) == (wq.FAILED, js.DISK_LOW) and "disk is full" in got["note"]
    assert f"{disk['gib']} GiB free" in got["note"] and kept["state"] == wq.PENDING, "batch work only waits"
    assert [c[0] for c in _cuts()] == ["monitor_disk_client_floor"], "the floor records its cut"


def test_a_client_job_is_not_refused_above_the_floor_or_without_a_disk_pause(tmp_path, disk):
    image = _image(tmp_path)
    disk["gib"] = 0.5
    assert disk_clients.refuse_below_floor() == [], "no disk pause, no refusal"
    monitor.pause_all(REASON)
    disk["gib"] = monitor.DISK_CLIENT_FLOOR_GIB
    assert disk_clients.refuse_below_floor() == [] and wq.get(image["id"])["state"] == wq.PENDING
    queue_pause.pause("looking at a lane")
    disk["gib"] = 0.5
    assert disk_clients.refuse_below_floor() == [], "an owner's pause is not the disk's to refuse under"


def test_a_pause_on_a_volume_it_cannot_read_holds_a_client_job_without_failing_it(tmp_path):
    queue_pause.pause(REASON, disk=str(paths.home() / "gone" / "volume"))
    image = _image(tmp_path)
    assert not OPEN()[0] and wq._startable({}, time.time()) is None
    assert disk_clients.refuse_below_floor() == [] and wq.get(image["id"])["state"] == wq.PENDING


def test_the_disk_pause_lifts_where_a_disk_hovering_at_34_gib_clears_it(disk):
    monitor.pause_all(REASON)
    disk["gib"] = 34.0
    ok, why = OPEN()
    assert ok and not queue_pause.paused() and "paused lifted" in why
    monitor.pause_all(REASON)
    disk["gib"] = monitor.DISK_PAUSE_GIB + monitor.DISK_RESUME_GIB - 0.1
    assert not OPEN()[0] and queue_pause.paused(), "still inside the margin that keeps the queue from flapping"


def test_a_failing_image_lane_names_the_queue_pause_that_holds_it(disk):
    monitor.pause_all(REASON)
    rep = {lane: {"windows": {"1h": (0, 2)}, "last_failure": {"at": 1.0, "reason": "timeout"}, "failing_since": 1.0, "outage": True}
           for lane in ("image", "code")}
    lines = serving_probe.lines(rep, 7200.0, disk_clients.note(), disk_clients.queued_lanes())
    image, code = lines
    assert "queue paused" in image and "GiB free" in image and "queue paused" not in code
