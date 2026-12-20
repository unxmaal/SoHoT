"""The callers that ask how much serving holds stop counting the stems serving_hold released. #2536, #2322."""
import pytest

from harness import context, interactive, memory_wait, serving_hold
from harness import workqueue as wq

GIB = 1024 ** 3
PLAN = {"url": "http://127.0.0.1:18083", "bytes": 12 * GIB, "lanes": {"code": {"stem": "Code-9B", "bytes": 7 * GIB},
                                                                      "decide": {"stem": "Decide-4B", "bytes": 5 * GIB}}}


@pytest.fixture
def one_released(monkeypatch):
    monkeypatch.setattr(interactive, "read", lambda: PLAN)
    monkeypatch.setattr(interactive, "windowed", lambda now=None: False)
    monkeypatch.setattr(serving_hold, "released_at", lambda: {"Decide-4B": 1.0})


def test_the_router_refusal_names_only_what_is_still_held(one_released):
    why = context._too_big_why(30 * GIB, 20 * GIB)
    assert "7.0 GiB of the machine held" in why


def test_memory_wait_lists_only_the_stems_still_pinned(one_released):
    assert memory_wait.pinned() == [("Code-9B", 7.0)]


def test_memory_wait_lists_nothing_when_every_stem_is_released(one_released, monkeypatch):
    monkeypatch.setattr(serving_hold, "released_at", lambda: {"Decide-4B": 1.0, "Code-9B": 1.0})
    assert memory_wait.pinned() == []


def test_a_job_needs_no_window_when_the_only_pinned_stem_is_released(monkeypatch):
    plan = {"url": PLAN["url"], "bytes": 5 * GIB, "lanes": {"decide": PLAN["lanes"]["decide"]}}
    monkeypatch.setattr(interactive, "read", lambda: plan)
    monkeypatch.setattr(interactive, "windowed", lambda now=None: False)
    monkeypatch.setattr(serving_hold, "released_at", lambda: {"Decide-4B": 1.0})
    monkeypatch.setattr(wq, "itemized", lambda job: True)
    monkeypatch.setattr("harness.screen_window.wanted", lambda gb: True)
    assert not wq._windowed({}, type("N", (), {"gb": 40.0})())


def test_a_job_still_wants_the_window_while_a_pinned_stem_is_held(one_released, monkeypatch):
    monkeypatch.setattr(wq, "itemized", lambda job: True)
    monkeypatch.setattr("harness.screen_window.wanted", lambda gb: True)
    assert wq._windowed({}, type("N", (), {"gb": 40.0})())
