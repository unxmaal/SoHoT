from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from harness import battery

pytestmark = pytest.mark.nested_run

REPO = Path(__file__).resolve().parent.parent


def _task() -> battery.Task:
    tasks = {t.id: t for t in battery.load_tasks(REPO / "evals" / "agent_battery")}
    return tasks["kb"]


def _work(tmp_path: Path) -> tuple[battery.Task, Path]:
    task = _task()
    return task, battery.prepare(task, tmp_path / "work")


def test_grader_fails_on_the_fixture(tmp_path):
    task, work = _work(tmp_path)
    ok, _ = battery.grade(task, work)
    assert ok is False


def test_grader_passes_on_the_solution(tmp_path):
    task, work = _work(tmp_path)
    shutil.copytree(task.solution, work, dirs_exist_ok=True)
    ok, detail = battery.grade(task, work)
    assert ok is True, detail


def test_grader_rejects_a_near_miss(tmp_path):
    task, work = _work(tmp_path)
    shutil.copytree(task.solution.parent / "near_miss", work, dirs_exist_ok=True)
    ok, _ = battery.grade(task, work)
    assert ok is False


def test_grader_rejects_a_missing_answer(tmp_path):
    task, work = _work(tmp_path)
    assert battery.grade(task, work)[0] is False


def test_grader_rejects_the_package_inside_a_longer_answer(tmp_path):
    task, work = _work(tmp_path)
    (work / "ANSWER.txt").write_text("use @earendil-works/pi-coding-agent today\n", encoding="utf-8")
    assert battery.grade(task, work)[0] is False


def test_grader_ignores_surrounding_whitespace(tmp_path):
    task, work = _work(tmp_path)
    (work / "ANSWER.txt").write_bytes(b"  @earendil-works/pi-coding-agent \r\n")
    ok, detail = battery.grade(task, work)
    assert ok is True, detail
