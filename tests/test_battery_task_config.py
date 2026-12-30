from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from harness import battery

pytestmark = pytest.mark.nested_run

REPO = Path(__file__).resolve().parent.parent


def _task() -> battery.Task:
    tasks = {t.id: t for t in battery.load_tasks(REPO / "evals" / "agent_battery")}
    return tasks["config"]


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


def _solved_with(tmp_path: Path, old: str, new: str) -> tuple[battery.Task, Path]:
    task, work = _work(tmp_path)
    shutil.copytree(task.solution, work, dirs_exist_ok=True)
    p = work / "config.toml"
    text = p.read_text(encoding="utf-8")
    assert old in text
    p.write_text(text.replace(old, new), encoding="utf-8")
    return task, work


def test_grader_rejects_another_key_changed(tmp_path):
    task, work = _solved_with(tmp_path, "port = 8080", "port = 9090")
    assert battery.grade(task, work)[0] is False


def test_grader_rejects_the_other_table_raised_too(tmp_path):
    task, work = _solved_with(tmp_path, "max_workers = 2", "max_workers = 8")
    assert battery.grade(task, work)[0] is False


def test_grader_rejects_a_float(tmp_path):
    task, work = _solved_with(tmp_path, "max_workers = 8", "max_workers = 8.0")
    assert battery.grade(task, work)[0] is False


def test_grader_rejects_invalid_toml(tmp_path):
    task, work = _solved_with(tmp_path, "port = 8080", "port = = 8080")
    assert battery.grade(task, work)[0] is False
