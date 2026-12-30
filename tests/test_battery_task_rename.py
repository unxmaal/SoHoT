from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from harness import battery

pytestmark = pytest.mark.nested_run

REPO = Path(__file__).resolve().parent.parent


def _task() -> battery.Task:
    tasks = {t.id: t for t in battery.load_tasks(REPO / "evals" / "agent_battery")}
    return tasks["rename"]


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


def _solved(tmp_path: Path) -> tuple[battery.Task, Path]:
    task, work = _work(tmp_path)
    shutil.copytree(task.solution, work, dirs_exist_ok=True)
    return task, work


def test_grader_rejects_a_leftover_comment(tmp_path):
    task, work = _solved(tmp_path)
    with (work / "cli.py").open("a", encoding="utf-8") as f:
        f.write("# was get_user\n")
    assert battery.grade(task, work)[0] is False


def test_grader_rejects_another_new_name(tmp_path):
    task, work = _solved(tmp_path)
    for rel in ("users.py", "api.py", "cli.py", "tests/test_users.py"):
        p = work / rel
        p.write_text(p.read_text(encoding="utf-8").replace("fetch_user", "lookup_user"), encoding="utf-8")
    assert battery.grade(task, work)[0] is False


def test_grader_rejects_a_rename_that_breaks_behavior(tmp_path):
    task, work = _solved(tmp_path)
    p = work / "api.py"
    p.write_text(p.read_text(encoding="utf-8").replace('["name"]', '["id"]'), encoding="utf-8")
    assert battery.grade(task, work)[0] is False
