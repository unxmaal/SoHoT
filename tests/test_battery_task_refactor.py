from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from harness import battery

pytestmark = pytest.mark.nested_run

REPO = Path(__file__).resolve().parent.parent


def _task() -> battery.Task:
    tasks = {t.id: t for t in battery.load_tasks(REPO / "evals" / "agent_battery")}
    return tasks["refactor"]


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


def _edit(work: Path, old: str, new: str) -> None:
    p = work / "orders.py"
    text = p.read_text(encoding="utf-8")
    assert old in text
    p.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_grader_rejects_a_validate_that_checks_nothing(tmp_path):
    task, work = _solved(tmp_path)
    _edit(work, '    if not order.get("id"):\n        raise ValueError("order id is required")\n    if order.get("qty", 0) <= 0:\n        raise ValueError("qty must be positive")\n\n\ndef create', '    if order.get("qty", 0) <= 0:\n        raise ValueError("qty must be positive")\n\n\ndef create')
    assert battery.grade(task, work)[0] is False


def test_grader_rejects_a_two_argument_validate(tmp_path):
    task, work = _solved(tmp_path)
    _edit(work, "def validate(order: dict)", "def validate(order: dict, strict: bool = True)")
    _edit(work, "    validate(order)\n    ORDERS[", "    validate(order, True)\n    ORDERS[")
    _edit(work, "    validate(order)\n    if order", "    validate(order, True)\n    if order")
    assert battery.grade(task, work)[0] is False


def test_grader_rejects_create_that_skips_validate(tmp_path):
    task, work = _solved(tmp_path)
    _edit(work, "    validate(order)\n    ORDERS[", "    _check(order)\n    ORDERS[")
    _edit(work, "\n\ndef create_order", "\n\n_check = validate\n\n\ndef create_order")
    assert battery.grade(task, work)[0] is False


def test_grader_rejects_update_that_skips_validate(tmp_path):
    task, work = _solved(tmp_path)
    _edit(work, "    validate(order)\n    if order", "    _check(order)\n    if order")
    _edit(work, "\n\ndef create_order", "\n\n_check = validate\n\n\ndef create_order")
    assert battery.grade(task, work)[0] is False


def test_grader_rejects_an_inline_check_beside_the_call(tmp_path):
    task, work = _solved(tmp_path)
    _edit(work, "    validate(order)\n    ORDERS[", '    validate(order)\n    if order["qty"] > 99:\n        raise ValueError("too many")\n    ORDERS[')
    assert battery.grade(task, work)[0] is False
