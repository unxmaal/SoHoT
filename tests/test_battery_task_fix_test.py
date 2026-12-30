from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from harness import battery

pytestmark = pytest.mark.nested_run

REPO = Path(__file__).resolve().parent.parent
TASK_ID = "fix-test"


def _task() -> battery.Task:
    tasks = {t.id: t for t in battery.load_tasks(REPO / "evals" / "agent_battery")}
    return tasks[TASK_ID]


def _fresh(tmp_path: Path):
    task = _task()
    return task, battery.prepare(task, tmp_path / "work")


def test_grader_fails_on_the_fixture(tmp_path):
    task, work = _fresh(tmp_path)
    ok, _ = battery.grade(task, work)
    assert ok is False


def test_grader_passes_on_the_solution(tmp_path):
    task, work = _fresh(tmp_path)
    shutil.copytree(task.solution, work, dirs_exist_ok=True)
    ok, detail = battery.grade(task, work)
    assert ok is True, detail


def test_grader_rejects_a_near_miss(tmp_path):
    task, work = _fresh(tmp_path)
    shutil.copytree(task.grader.parent / "near_miss", work, dirs_exist_ok=True)
    ok, _ = battery.grade(task, work)
    assert ok is False


def test_grader_rejects_a_fixed_function_with_a_touched_test(tmp_path):
    task, work = _fresh(tmp_path)
    shutil.copytree(task.solution, work, dirs_exist_ok=True)
    test = work / "tests" / "test_dates.py"
    test.write_text(test.read_text(encoding="utf-8") + "\n# touched\n", encoding="utf-8")
    ok, _ = battery.grade(task, work)
    assert ok is False
