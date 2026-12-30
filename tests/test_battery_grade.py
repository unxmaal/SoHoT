from __future__ import annotations

import subprocess
from pathlib import Path

from harness import battery


def _task(tmp_path: Path, grader: str) -> battery.Task:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    solution = tmp_path / "solution"
    solution.mkdir()
    (tmp_path / "prompt.txt").write_text("go\n", encoding="utf-8")
    (tmp_path / "grade.sh").write_text(grader, encoding="utf-8")
    return battery.Task("t", "go\n", repo, tmp_path / "grade.sh", solution)


def test_prepare_makes_a_git_repo_without_the_grader(tmp_path):
    task = _task(tmp_path, "exit 0\n")
    work = battery.prepare(task, tmp_path / "work")
    assert (work / "a.txt").is_file()
    assert not (work / "grade.sh").exists()
    count = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=work, capture_output=True, text=True)
    assert count.stdout.strip() == "1"


def test_grade_runs_in_the_work_copy(tmp_path):
    task = _task(tmp_path, "test -f DONE\n")
    work = battery.prepare(task, tmp_path / "work")
    assert battery.grade(task, work)[0] is False
    (work / "DONE").write_text("", encoding="utf-8")
    assert battery.grade(task, work)[0] is True


def test_grade_is_bounded(tmp_path, monkeypatch):
    task = _task(tmp_path, "exec sleep 5\n")
    work = battery.prepare(task, tmp_path / "work")
    monkeypatch.setattr(battery, "GRADE_S", 1.0)
    assert battery.grade(task, work) == (False, "timeout")


def test_grader_sees_python(tmp_path):
    task = _task(tmp_path, 'test -n "$PYTHON"\n')
    work = battery.prepare(task, tmp_path / "work")
    assert battery.grade(task, work)[0] is True


def test_prepare_commits_the_fixture_files(tmp_path):
    task = _task(tmp_path, "exit 0\n")
    work = battery.prepare(task, tmp_path / "work")
    tracked = subprocess.run(["git", "ls-files"], cwd=work, capture_output=True, text=True)
    assert tracked.stdout.split() == ["a.txt"]


def test_grade_failure_detail_is_the_output_tail(tmp_path):
    task = _task(tmp_path, "printf 'HEAD%0300d' 0; echo oops >&2; exit 1\n")
    work = battery.prepare(task, tmp_path / "work")
    ok, detail = battery.grade(task, work)
    assert ok is False
    assert len(detail) == 200 and detail.endswith("oops\n") and "HEAD" not in detail
