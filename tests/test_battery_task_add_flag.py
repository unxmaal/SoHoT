from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from harness import battery

pytestmark = pytest.mark.nested_run

REPO = Path(__file__).resolve().parent.parent


def _task() -> battery.Task:
    tasks = {t.id: t for t in battery.load_tasks(REPO / "evals" / "agent_battery")}
    return tasks["add-flag"]


def test_grader_fails_on_the_fixture(tmp_path):
    task = _task()
    work = battery.prepare(task, tmp_path / "work")
    ok, _ = battery.grade(task, work)
    assert ok is False


def test_grader_passes_on_the_solution(tmp_path):
    task = _task()
    work = battery.prepare(task, tmp_path / "work")
    shutil.copytree(task.solution, work, dirs_exist_ok=True)
    ok, detail = battery.grade(task, work)
    assert ok is True, detail


def test_grader_rejects_a_near_miss(tmp_path):
    task = _task()
    work = battery.prepare(task, tmp_path / "work")
    shutil.copytree(task.grader.parent / "near_miss", work, dirs_exist_ok=True)
    ok, _ = battery.grade(task, work)
    assert ok is False


def test_grader_runs_the_fixture_tests(tmp_path):
    task = _task()
    work = battery.prepare(task, tmp_path / "work")
    shutil.copytree(task.solution, work, dirs_exist_ok=True)
    (work / "tests" / "test_broken.py").write_text("def test_broken():\n    assert False\n", encoding="utf-8")
    ok, _ = battery.grade(task, work)
    assert ok is False
