from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from harness import battery

pytestmark = pytest.mark.nested_run

REPO = Path(__file__).resolve().parent.parent
TASK_ID = "add-tests"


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


# Tests that pass on the original and leave exactly one mutant alive.
_WEAK = {
    "m1": 'assert parse_duration("2h") == 7200',
    "m2": 'assert parse_duration("5m") == 300\n    assert parse_duration("1m30s") == 90',
    "m3": 'assert parse_duration("1m30s") == 90\n    assert parse_duration("2h") == 7200',
}


def _overlay_tests(work: Path, body: str) -> None:
    (work / "tests").mkdir(exist_ok=True)
    (work / "tests" / "test_durations.py").write_text(
        f"from durations import parse_duration\n\n\ndef test_x():\n    {body}\n", encoding="utf-8"
    )


@pytest.mark.parametrize("mutant", sorted(_WEAK))
def test_grader_rejects_tests_that_miss_one_mutant(tmp_path, mutant):
    task, work = _fresh(tmp_path)
    _overlay_tests(work, _WEAK[mutant])
    ok, detail = battery.grade(task, work)
    assert ok is False
    assert mutant in detail


def test_grader_rejects_tests_failing_on_the_original(tmp_path):
    task, work = _fresh(tmp_path)
    _overlay_tests(work, 'assert parse_duration("1h") == 1')
    ok, detail = battery.grade(task, work)
    assert ok is False
    assert "original" in detail


def test_grader_undoes_an_edit_to_durations(tmp_path):
    task, work = _fresh(tmp_path)
    shutil.copytree(task.solution, work, dirs_exist_ok=True)
    (work / "durations.py").write_text("def parse_duration(text):\n    return 0\n", encoding="utf-8")
    ok, detail = battery.grade(task, work)
    assert ok is True, detail
    assert (work / "durations.py").read_text(encoding="utf-8") == (task.repo / "durations.py").read_text(encoding="utf-8")
