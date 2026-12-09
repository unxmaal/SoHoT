"""Serving writes capacity.json and evals can admit against it behind capacity_source; at the default nothing changes. #2415."""
import json
import os

import pytest

from harness import admission, capacity, containers, contention, interactive, memory, needs_you, pressure, serving_hold
from harness import memory_store as ms

GIB = 1024 ** 3
NOW = 1_800_000_000.0
PLAN = {"url": "http://127.0.0.1:18083", "bytes": 12 * GIB, "lanes": {"code": {"stem": "Code-9B", "bytes": 7 * GIB},
                                                                      "decide": {"stem": "Decide-4B", "bytes": 5 * GIB}}}
NORMAL = lambda: pressure.Pressure(level=pressure.NORMAL)  # noqa: E731


@pytest.fixture
def machine(monkeypatch):
    """A machine with a reserve, a pinned set, a Docker VM and the memory the test sets free."""
    state = {"available": 200.0}
    monkeypatch.setattr(admission, "admit", admission.admit.real)
    monkeypatch.setattr(memory, "available_gb", lambda: state["available"])
    monkeypatch.setattr(memory, "ceiling_gb", lambda: 80.0)
    monkeypatch.setattr(memory, "measured_reserve_gb", lambda conn=None: 10.0)
    monkeypatch.setattr(containers, "vm_gb", lambda *a, **k: 2.0)
    monkeypatch.setattr(interactive, "read", lambda: PLAN)
    monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.IN_PROCESS)
    return state


def _need(gb, resident=()):
    return admission.Need(gb, [("m", gb)] if gb else [], list(resident))


def _fresh(monkeypatch, written=NOW):
    got = capacity.write(written)
    monkeypatch.setattr(capacity.time, "time", lambda: NOW)
    return got


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/capacity.py:write")
def test_the_next_write_follows_a_changed_pinned_set_and_ceiling(machine, monkeypatch):
    capacity.write(NOW)
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 30 * GIB)
    monkeypatch.setattr(memory, "ceiling_gb", lambda: 64.0)
    got = capacity.write(NOW + 30)
    assert json.loads(capacity.path().read_text(encoding="utf-8")) == got
    assert got["held_bytes"] == 30 * GIB and got["leftover_bytes"] == 34 * GIB and got["written_at"] == NOW + 30


def test_the_writer_records_what_serving_holds_and_leaves_over(machine):
    got = capacity.write(NOW)
    assert json.loads(capacity.path().read_text(encoding="utf-8")) == got
    assert got["schema"] == capacity.SCHEMA and got["written_at"] == NOW and got["release"]
    assert got["pinned"] == ["Code-9B", "Decide-4B"] and got["held_bytes"] == 12 * GIB
    assert got["ceiling_bytes"] == 80 * GIB and got["leftover_bytes"] == 68 * GIB


def test_the_writer_names_the_stems_serving_released(machine, monkeypatch):
    monkeypatch.setattr(serving_hold, "released_at", lambda: {"Decide-4B": NOW - 5, "Gone-1B": NOW})
    got = capacity.snapshot(NOW)
    assert got["released"] == ["Decide-4B"]


def test_the_writer_replaces_the_file_in_one_rename_and_leaves_no_temp(machine, monkeypatch):
    capacity.write(NOW - 100)
    seen = []
    real = capacity.atomic_file.replace

    def spy(src, dst):
        seen.append(json.loads(open(src, encoding="utf-8").read())["written_at"])
        assert json.loads(capacity.path().read_text(encoding="utf-8"))["written_at"] == NOW - 100, "the old record stays whole until the rename"
        real(src, dst)

    monkeypatch.setattr(capacity.atomic_file, "replace", spy)
    capacity.write(NOW)
    assert seen == [NOW] and json.loads(capacity.path().read_text(encoding="utf-8"))["written_at"] == NOW
    assert [p for p in os.listdir(capacity.path().parent) if p.endswith(".tmp") and "capacity" in p] == []


def test_a_missing_file_is_zero_leftover_and_says_so(machine):
    got = capacity.read(NOW)
    assert not got.usable and got.leftover_bytes == 0 and "missing" in got.why


@pytest.mark.parametrize("body", ["{not json", "[]", json.dumps({"written_at": NOW}), json.dumps({"leftover_bytes": 5})])
def test_a_file_that_cannot_be_read_is_zero_leftover(machine, body):
    capacity.path().write_text(body, encoding="utf-8")
    got = capacity.read(NOW)
    assert not got.usable and got.leftover_bytes == 0


def test_a_file_older_than_the_bound_is_zero_leftover_and_one_inside_it_is_read(machine):
    capacity.write(NOW)
    fresh = capacity.read(NOW + capacity.STALE_S - 1)
    assert fresh.usable and fresh.leftover_bytes == 68 * GIB and fresh.release
    old = capacity.read(NOW + capacity.STALE_S + 1)
    assert not old.usable and old.leftover_bytes == 0 and "serving has stopped writing it" in old.why


@pytest.mark.parametrize("held", [0, 12 * GIB, 80 * GIB, 90 * GIB])
@pytest.mark.parametrize("gb", [None, 0.0, 4.0, 40.0, 60.0])
@pytest.mark.parametrize("free", [200.0, 50.0])
def test_both_sources_give_the_same_admit_decision_on_the_same_machine_facts(machine, monkeypatch, held, gb, free):
    machine["available"] = free
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: held)
    leases = [{"mem_gb": 5.0}]
    need = admission.Need(gb, [("m", gb)] if gb else [], why="unpriced")
    want = admission.admit(need, leases, sample=NORMAL)
    assert capacity.CAPACITY_SOURCE == capacity.IN_PROCESS
    capacity.write(NOW)
    monkeypatch.setattr(capacity.time, "time", lambda: NOW)
    monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.FILE)
    got = admission.admit(need, leases, sample=NORMAL)
    assert got[0] == want[0]
    assert memory.held_gb() == pytest.approx(min(held, 80 * GIB) / GIB + 2.0)
    if held <= 80 * GIB:
        monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.IN_PROCESS)
        assert capacity.pinned_gb() == pytest.approx(held / GIB) and got[1] == want[1]


def test_with_the_file_as_source_a_stale_file_admits_nothing_that_loads_and_says_why(machine, monkeypatch):
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 12 * GIB)
    assert admission.admit(_need(4.0), [], sample=NORMAL)[0]
    capacity.write(NOW - capacity.STALE_S - 60)
    monkeypatch.setattr(capacity.time, "time", lambda: NOW)
    monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.FILE)
    ok, why = admission.admit(_need(4.0), [], sample=NORMAL)
    assert not ok and "needs 4.0 GiB" in why and "82.0 GiB held by pinned models" in why
    assert admission.admit(_need(0.0, ["m"]), [], sample=NORMAL)[0], "a resident model loads nothing"


def test_the_file_as_source_admits_against_leftover_serving_wrote_not_the_plan_in_process(machine, monkeypatch):
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 12 * GIB)
    capacity.write(NOW)
    monkeypatch.setattr(capacity.time, "time", lambda: NOW)
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 0)
    monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.FILE)
    assert admission.admit(_need(60.0), [], sample=NORMAL)[0] is False, "68 less reserve 10 and Docker VM 2 leaves 56"
    assert admission.admit(_need(50.0), [], sample=NORMAL)[0] is True


def test_the_gate_waits_on_a_missing_file_only_when_the_file_is_the_source_and_says_why(machine, monkeypatch):
    conn = ms.connect()
    assert contention.verdict(conn, NOW, NORMAL)["open"], "default: nothing reads the file"
    monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.FILE)
    got = contention.verdict(conn, NOW, NORMAL)
    assert not got["open"] and "serving capacity unavailable" in got["why"] and "missing" in got["why"]
    assert contention.verdict(conn, NOW, NORMAL, since=NOW - 10)["open"], "a deploy loads no model and never waits on capacity"
    capacity.write(NOW)
    assert contention.verdict(conn, NOW, NORMAL)["open"]


def test_starvation_is_timed_from_the_first_unusable_read_and_named_on_needs_you_after_the_bound(machine, monkeypatch):
    monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.FILE)
    assert capacity.tick(NOW, act=False) == [] and capacity.starved_since() is None, "a dry run times nothing"
    monkeypatch.setattr(capacity, "write", lambda now=None: {})
    lines = capacity.tick(NOW + 60)
    assert capacity.starved_since() == NOW + 60
    since = capacity.starved_since()
    assert any("no leftover from serving" in x for x in lines)
    assert needs_you.read_capacity(since + capacity.STARVE_ALERT_S - 1) == {"rows": []}
    rows = needs_you.read_capacity(since + capacity.STARVE_ALERT_S)["rows"]
    assert len(rows) == 1 and rows[0]["since"] == since
    cond = needs_you._capacity({"stops": {"capacity": {"rows": rows}}})
    assert cond[0]["key"] == "capacity-starved" and "missing" in cond[0]["why"]


def test_starvation_clears_once_serving_writes_a_fresh_file(machine, monkeypatch):
    monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.FILE)
    capacity.note_starvation(NOW)
    assert capacity.starved_since() == NOW
    capacity.write(NOW + 30)
    assert capacity.tick(NOW + 30) == [] and capacity.starved_since() is None


def test_at_the_default_source_the_tick_writes_the_file_and_times_no_starvation(machine):
    assert capacity.tick(NOW) == []
    assert capacity.read(NOW).usable and capacity.starved_since() is None
    assert needs_you.read_capacity(NOW + 10 ** 7) == {"rows": []}


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/capacity.py:starved_since:except")
def test_a_starvation_mark_that_cannot_be_read_is_not_taken_for_none(machine, monkeypatch):
    assert capacity.starved_since() is None
    capacity._starved_path().write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):
        capacity.starved_since()
    monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.FILE)
    with pytest.raises(ValueError):
        capacity.note_starvation(NOW)
    assert capacity.note_starvation(NOW + 60) == NOW + 60 and capacity.starved_since() == NOW + 60
