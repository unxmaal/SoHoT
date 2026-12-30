from pathlib import Path

from harness import battery
from harness.battery import Task, load_tasks


def _task_dir(root: Path, name: str, prompt: str = "do it\n", grade: bool = True) -> Path:
    d = root / name
    (d / "repo").mkdir(parents=True)
    (d / "solution").mkdir()
    (d / "prompt.txt").write_text(prompt, encoding="utf-8")
    if grade:
        (d / "grade.sh").write_text("exit 0\n", encoding="utf-8")
    return d


def test_loads_a_task_dir(tmp_path):
    root = tmp_path / "root"
    _task_dir(root, "t1")
    tasks = load_tasks(root)
    assert len(tasks) == 1
    t = tasks[0]
    assert isinstance(t, Task)
    assert t.id == "t1"
    assert t.prompt == "do it\n"
    assert t.repo == root / "t1" / "repo"
    assert t.grader == root / "t1" / "grade.sh"
    assert t.solution == root / "t1" / "solution"


def test_skips_a_dir_without_grade(tmp_path):
    root = tmp_path / "root"
    _task_dir(root, "t1")
    _task_dir(root, "t2", grade=False)
    assert [t.id for t in load_tasks(root)] == ["t1"]


def test_sorted_by_id(tmp_path):
    root = tmp_path / "root"
    for name in ("t3", "t1", "t2"):
        _task_dir(root, name)
    assert [t.id for t in load_tasks(root)] == ["t1", "t2", "t3"]


def test_missing_root_is_empty(tmp_path):
    assert load_tasks(tmp_path / "nope") == []


def test_skips_a_dir_without_repo_or_solution(tmp_path):
    import shutil
    root = tmp_path / "root"
    _task_dir(root, "t1")
    shutil.rmtree(_task_dir(root, "t2") / "repo")
    shutil.rmtree(_task_dir(root, "t3") / "solution")
    assert [t.id for t in load_tasks(root)] == ["t1"]
