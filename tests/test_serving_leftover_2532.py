"""Leftover capacity stops counting the stems serving_hold released. #2532, #2322."""
import json

import pytest

from harness import capacity, interactive, memory, serving_hold

GIB = 1024 ** 3
NOW = 1_800_000_000.0
PLAN = {"url": "http://127.0.0.1:18083", "bytes": 12 * GIB, "lanes": {"code": {"stem": "Code-9B", "bytes": 7 * GIB},
                                                                      "decide": {"stem": "Decide-4B", "bytes": 5 * GIB}}}


@pytest.fixture
def machine(monkeypatch):
    monkeypatch.setattr(memory, "ceiling_gb", lambda: 80.0)
    monkeypatch.setattr(interactive, "read", lambda: PLAN)
    monkeypatch.setattr(serving_hold, "released_at", lambda: {})
    monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.IN_PROCESS)


def _released(monkeypatch, *stems):
    monkeypatch.setattr(serving_hold, "released_at", lambda: {s: NOW - 60 for s in stems})


def test_a_stem_serving_hold_released_is_not_held_bytes(machine, monkeypatch):
    _released(monkeypatch, "Decide-4B")
    got = capacity.snapshot(NOW)
    assert got["held_bytes"] == 7 * GIB and got["leftover_bytes"] == 73 * GIB
    assert got["released"] == ["Decide-4B"]


def test_every_stem_released_leaves_the_whole_ceiling(machine, monkeypatch):
    _released(monkeypatch, "Decide-4B", "Code-9B")
    assert capacity.snapshot(NOW)["leftover_bytes"] == 80 * GIB


def test_evals_admit_against_the_released_bytes_in_process_too(machine, monkeypatch):
    _released(monkeypatch, "Code-9B")
    assert capacity.pinned_gb() == pytest.approx(5.0)


def test_evals_admit_against_the_released_bytes_through_the_file(machine, monkeypatch):
    _released(monkeypatch, "Code-9B")
    capacity.write(NOW)
    monkeypatch.setattr(capacity, "CAPACITY_SOURCE", capacity.FILE)
    monkeypatch.setattr(capacity.time, "time", lambda: NOW)
    assert capacity.pinned_gb(NOW) == pytest.approx(5.0)
    assert json.loads(capacity.path().read_text(encoding="utf-8"))["held_bytes"] == 5 * GIB


def test_a_window_that_already_dropped_a_stem_is_not_subtracted_twice(machine, monkeypatch):
    monkeypatch.setattr(interactive, "windowed", lambda now=None: True)
    monkeypatch.setattr(interactive, "window_kept", lambda now=None: {"Code-9B"})
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 7 * GIB)
    _released(monkeypatch, "Decide-4B")
    assert capacity.snapshot(NOW)["held_bytes"] == 7 * GIB


def test_a_kept_stem_in_a_window_that_serving_hold_also_released_is_subtracted_once(machine, monkeypatch):
    monkeypatch.setattr(interactive, "windowed", lambda now=None: True)
    monkeypatch.setattr(interactive, "window_kept", lambda now=None: {"Code-9B"})
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 7 * GIB)
    _released(monkeypatch, "Code-9B")
    assert capacity.snapshot(NOW)["held_bytes"] == 0


def test_held_bytes_is_zero_when_nothing_is_pinned_here(machine, monkeypatch):
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 0)
    _released(monkeypatch, "Code-9B")
    assert capacity.snapshot(NOW)["held_bytes"] == 0


def test_a_released_record_naming_a_stem_the_plan_lacks_changes_nothing(machine, monkeypatch):
    _released(monkeypatch, "Gone-1B")
    assert capacity.snapshot(NOW)["held_bytes"] == 12 * GIB
