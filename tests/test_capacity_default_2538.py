"""capacity_source defaults to file: a stale or missing capacity.json starts no eval and leaves serving alone, and held_back and standing_gb do not read it as 0 free. #2538, #2322."""
import json

import pytest

from harness import admission, capacity, containers, context, contention, interactive, memory, memory_wait, paths, pressure, prefilter
from harness import memory_store as ms
from harness import workqueue as wq

USES_CAPACITY_FILE = True

GIB = 1024 ** 3
NOW = 1_800_000_000.0
PLAN = {"url": "http://127.0.0.1:18083", "bytes": 12 * GIB, "lanes": {"code": {"stem": "Code-9B", "bytes": 7 * GIB},
                                                                      "decide": {"stem": "Decide-4B", "bytes": 5 * GIB}}}
NORMAL = lambda: pressure.Pressure(level=pressure.NORMAL)  # noqa: E731


@pytest.fixture
def machine(monkeypatch):
    """An eval home on a machine with a ceiling, a reserve, a Docker VM and a pinned set the plan says is held."""
    monkeypatch.setattr(admission, "admit", admission.admit.real)
    monkeypatch.setattr(memory, "standing_gb", memory.standing_gb.real)
    monkeypatch.setattr(memory, "available_gb", lambda: 200.0)
    monkeypatch.setattr(memory, "ceiling_gb", lambda: 80.0)
    monkeypatch.setattr(memory, "measured_reserve_gb", lambda conn=None: 10.0)
    monkeypatch.setattr(containers, "vm_gb", lambda *a, **k: 2.0)
    monkeypatch.setattr(interactive, "read", lambda: PLAN)
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 12 * GIB)
    monkeypatch.setattr(paths, "role", lambda: "scheduler")
    monkeypatch.setattr(capacity.time, "time", lambda: NOW)


def _record(held=30 * GIB, at=NOW):
    capacity.path().parent.mkdir(parents=True, exist_ok=True)
    capacity.path().write_text(json.dumps({"schema": 1, "written_at": at, "leftover_bytes": 80 * GIB - held, "held_bytes": held}),
                               encoding="utf-8")


def test_the_module_default_reads_the_file():
    assert capacity.CAPACITY_SOURCE == capacity.FILE and capacity.from_file()


@pytest.mark.parametrize("state", ["stale", "missing"])
def test_a_stale_or_missing_file_starts_no_eval(machine, state):
    if state == "stale":
        _record(at=NOW - capacity.STALE_S - 1)
    got = contention.verdict(ms.connect(), NOW, NORMAL)
    assert not got["open"] and "serving capacity unavailable" in got["why"]
    ok, why = admission.admit(admission.Need(4.0, [("m", 4.0)], []), [], sample=NORMAL)
    assert not ok and "needs 4.0 GiB" in why


@pytest.mark.parametrize("state", ["stale", "missing"])
def test_a_serving_home_never_waits_on_the_file_it_writes(machine, monkeypatch, state):
    monkeypatch.setattr(paths, "role", lambda: paths.SERVING)
    if state == "stale":
        _record(at=NOW - capacity.STALE_S - 1)
    assert not capacity.from_file() and capacity.gate(NOW) == ""
    assert contention.verdict(ms.connect(), NOW, NORMAL)["open"]
    assert memory.pinned_gb() == pytest.approx(12.0)
    assert admission.admit(admission.Need(4.0, [("m", 4.0)], []), [], sample=NORMAL)[0]
    assert capacity.tick(NOW, act=False) == [] and capacity.starved_since() is None, "serving times no starvation of itself"


def test_a_stale_file_does_not_read_as_0_free_to_held_back_and_standing_gb(machine):
    _record(held=30 * GIB, at=NOW - 10 * capacity.STALE_S)
    assert memory.pinned_gb() == pytest.approx(80.0), "admission still sees nothing left over"
    assert memory.standing_gb() == pytest.approx(80 - 10 - 30 - 2)
    assert memory.held_back(30.0) == ""
    assert "at most 38.0 GiB" in memory.held_back(40.0)


def test_a_missing_file_falls_back_to_the_plan_for_held_back_and_standing_gb(machine):
    assert not capacity.path().exists()
    assert memory.standing_gb() == pytest.approx(80 - 10 - 12 - 2)
    assert memory.held_back(50.0) == "" and "at most 56.0 GiB" in memory.held_back(60.0)


def test_a_fresh_file_gives_the_same_standing_figure(machine):
    _record(held=30 * GIB)
    assert memory.standing_gb() == pytest.approx(38.0) and memory.pinned_gb() == pytest.approx(30.0)


def test_the_prefilter_ceiling_does_not_move_with_a_stale_file(machine, monkeypatch):
    _record(held=30 * GIB, at=NOW - 10 * capacity.STALE_S)
    seen = []
    monkeypatch.setattr(prefilter, "_why", lambda *a: seen.append(a[-1]))
    prefilter.split(ms.connect(), [{"name": "m"}], standing=set())
    assert seen == [pytest.approx(80 - 10 - 2)]


def test_eval_side_planning_counts_what_the_file_says_serving_holds_not_the_plan(machine):
    _record(held=30 * GIB, at=NOW - 10 * capacity.STALE_S)
    assert "30.0 GiB of the machine held" in context._too_big_why(50 * GIB, 20 * GIB)
    assert capacity.standing_pinned_bytes() == 30 * GIB


def test_eval_side_planning_falls_back_to_the_plan_with_no_file(machine, monkeypatch):
    assert "12.0 GiB of the machine held" in context._too_big_why(50 * GIB, 20 * GIB)
    monkeypatch.setattr(interactive, "pinned", lambda: PLAN["lanes"])
    assert memory_wait.pinned() == [("Code-9B", 7.0), ("Decide-4B", 5.0)]


def test_a_window_is_wanted_only_while_serving_holds_something(machine, monkeypatch):
    monkeypatch.setattr(wq, "itemized", lambda job: True)
    monkeypatch.setattr("harness.screen_window.wanted", lambda gb: True)
    _record(held=0)
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 0)
    assert not wq._windowed({}, type("N", (), {"gb": 40.0})())
    _record(held=30 * GIB, at=NOW - 10 * capacity.STALE_S)
    assert wq._windowed({}, type("N", (), {"gb": 40.0})())
