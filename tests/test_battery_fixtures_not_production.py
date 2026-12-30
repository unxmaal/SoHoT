"""Battery fixtures under evals/agent_battery/ are model inputs, not production code (B1b)."""
from __future__ import annotations

from harness import knobs
from tests.gauntlet import registry

FIXTURE = "evals/agent_battery/fix-test/repo/dates.py"


def test_knob_inventory_skips_battery_fixtures():
    assert knobs._production(FIXTURE) is False


def test_knob_listing_skips_battery_dir(tmp_path):
    (tmp_path / "evals" / "agent_battery").mkdir(parents=True)
    (tmp_path / "evals" / "cases").mkdir()
    (tmp_path / "evals" / "run.py").write_text("", encoding="utf-8")
    assert knobs.production(tmp_path) == ("harness/", "evals/run.py")


def test_detectors_skip_battery_fixtures():
    assert registry.production(FIXTURE) is False


def test_evals_code_stays_production():
    assert knobs._production("evals/run.py")
    assert registry.production("evals/run.py")
    assert knobs._production("evals/cases/x.py") is False
