"""A job the owner let through a benchmark hold by name is not paused for that hold once it runs; served clients and a gpu hold still pause it (#2568)."""
import time

import pytest

from harness import contention, hold, watchdog as wd, watchdog_observe, workqueue as wq
from harness import memory_store as ms
from tests.test_watchdog import Fake, P

HOSTILE = "uv run soh drill hostile --out /x"


def _served(at, alias="sohot-code"):
    conn = ms.connect()
    conn.execute("INSERT INTO gateway_requests (at, alias, purpose, total_s) VALUES (?, ?, ?, ?)", (at, alias, "work", 0.3))
    conn.commit()
    conn.close()


def _found(tmp_path, now, despite):
    conn = ms.connect()
    try:
        fake = Fake(tmp_path, procs=[P(5000, 865, 5000, 300, HOSTILE)], jobs={"6963": 5000}, lock={"kind": "eval", "pid": 5000, "pgid": 5000},
                    rows={"6963": {"state": "running", "title": "drill", "requested_by": "cli", "despite_hold": int(despite)}},
                    contention=contention.reading(conn, now))
        found, _ = wd.judge(watchdog_observe.observe(fake, None, now))
    finally:
        conn.close()
    return [f for f in found if f.criterion == contention.CRITERION]


@pytest.fixture
def now():
    return time.time()


def _hold(scope, now):
    conn = ms.connect()
    hold.hold(conn, "owner: serving-home acceptance drill", scope=scope, now=now - 600)
    conn.close()


@pytest.mark.parametrize("despite", [True, False])
def test_a_benchmark_hold_is_never_held_against_a_running_job(tmp_path, now, despite):
    _hold(hold.BENCHMARKS, now)
    assert _found(tmp_path, now, despite) == []


def test_a_job_let_through_a_benchmark_hold_is_paused_once_a_client_is_served(tmp_path, now):
    _hold(hold.BENCHMARKS, now)
    _served(now - 60)
    got = _found(tmp_path, now, True)
    assert [f.subject.key for f in got] == ["job 6963"] and got[0].evidence["served"] == 1 and got[0].evidence["hold"] is None


@pytest.mark.parametrize("despite", [True, False])
def test_a_gpu_hold_pauses_a_running_job(tmp_path, now, despite):
    _hold(hold.GPU, now)
    got = _found(tmp_path, now, despite)
    assert [f.subject.key for f in got] == ["job 6963"] and got[0].evidence["hold"]


def test_only_a_measurement_job_is_gated_by_a_benchmark_hold_and_let_lifts_it_for_one_job(now):
    conn = ms.connect()
    drill_job = wq.add(["uv", "run", "soh", "drill", "hostile"], title="drill")
    adopt, other = (wq.add(["uv", "run", "soh", "adopt", "--lane", "code"], title=t) for t in ("adopt", "other"))
    held = hold.hold(conn, "owner: serving-home acceptance drill", now=now - 60)
    hold.let(conn, adopt["id"])
    assert not hold.measurement(drill_job) and not hold.held_back(conn, wq.get(drill_job["id"]), held)
    assert hold.held_back(conn, wq.get(other["id"]), held) and not hold.held_back(conn, wq.get(adopt["id"]), held)
