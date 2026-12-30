"""Case synthesis and technique triage do nothing while the owner's benchmark hold is set. #A1."""
import pytest

from harness import hold
from harness import memory_store as ms
from harness.commands import loop


def _boom(what):
    def f(*a, **k):
        raise AssertionError(f"{what} called")
    return f


def test_case_supply_skipped_when_held(monkeypatch):
    hold.hold(ms.connect(), "owner: test")
    monkeypatch.setattr("harness.case_supply.run", _boom("case_supply.run"))
    assert loop._case_supply() == []


def test_technique_triage_skipped_when_held(monkeypatch):
    hold.hold(ms.connect(), "owner: test")
    monkeypatch.setattr("harness.technique_triage.triage", _boom("technique_triage.triage"))
    got = loop._triage_lines(ms.connect(), run=True)
    assert isinstance(got, list) and got[0] == "\n=== technique triage ==="


def test_case_supply_runs_when_not_held(monkeypatch):
    calls = []

    def fake(store):
        calls.append(1)
        return []
    monkeypatch.setattr("harness.case_supply.run", fake)
    assert loop._case_supply() == []
    assert len(calls) == 1
