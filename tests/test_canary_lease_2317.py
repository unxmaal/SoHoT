"""The canary's isolated home still reads the gpu lease its parent holds on the live home; a lease row there is not "free". #2317."""
import os

import pytest

from harness import canary, exclusive, item_lease, paths, resources
from harness import memory_store as ms


def _become(monkeypatch, env):
    for key, value in env.items():
        if os.environ.get(key) != value:
            monkeypatch.setenv(key, value)


@pytest.mark.sqlite_store
def test_a_plant_child_sees_the_live_home_s_lease_its_parent_holds(tmp_path, monkeypatch):
    conn = ms.connect()
    lease = item_lease.take(conn, resources.GPU, f"eval pid {os.getpid()}", state="eval", detail="eval")
    conn.close()
    lease_id = lease["id"] if isinstance(lease, dict) else lease
    env = canary.child_env(tmp_path / "iso" / "stt-known-worse")
    monkeypatch.setenv(exclusive.LEASE_ENV, str(lease_id))
    _become(monkeypatch, env)
    assert paths.home() != paths.machine_home()
    assert exclusive._inherited() is True


@pytest.mark.sqlite_store
def test_a_released_lease_is_still_lost_to_a_plant_child(tmp_path, monkeypatch):
    conn = ms.connect()
    lease = item_lease.take(conn, resources.GPU, f"eval pid {os.getpid()}", state="eval", detail="eval")
    lease_id = lease["id"] if isinstance(lease, dict) else lease
    item_lease.release(conn, lease_id)
    conn.close()
    env = canary.child_env(tmp_path / "iso" / "gguf-first")
    monkeypatch.setenv(exclusive.LEASE_ENV, str(lease_id))
    _become(monkeypatch, env)
    with pytest.raises(exclusive.LeaseLost):
        exclusive._inherited()


def _receipt(plants, started):
    import json
    d = canary.receipts()
    d.mkdir(parents=True, exist_ok=True)
    (d / "canary-20261205-040006.json").write_text(json.dumps({"started": started, "finished": started, "leaked": 0,
                                                              "ok": not plants, "plants": plants}), encoding="utf-8")


def test_a_canary_whose_plants_missed_is_a_needs_you_line(tmp_path):
    import time

    from test_needs_you_2134 import gather, keys

    assert "canary-failing" not in keys(gather(tmp_path, now=time.time())), "no receipt yet is the morning's line, not an alert"
    _receipt([{"plant": "gguf-first", "ok": True}], time.time())
    assert "canary-failing" not in keys(gather(tmp_path, now=time.time()))
    _receipt([{"plant": "gguf-first", "ok": False, "invalid": ""}], time.time())
    got = gather(tmp_path, now=time.time())
    assert "canary-failing" in keys(got)
    assert "gguf-first" in next(c for c in got["needs_you"] if c["key"] == "canary-failing")["why"]


def test_a_skipped_canary_is_named_as_not_run_not_failing(tmp_path):
    import json
    import time

    from test_needs_you_2134 import gather

    d = canary.receipts()
    d.mkdir(parents=True, exist_ok=True)
    now = time.time()
    (d / "canary-20261212-040006.json").write_text(json.dumps({
        "started": now, "finished": now, "leaked": 0, "ok": False, "plants": [],
        "skipped": "no turn on the GPU"}), encoding="utf-8")
    row = next(c for c in gather(tmp_path, now=time.time())["needs_you"] if c["key"] == "canary-failing")
    assert row["title"] == "The canary did not run" and "no turn" in row["why"]
