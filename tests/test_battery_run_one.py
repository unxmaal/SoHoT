from __future__ import annotations

import json
import subprocess
from pathlib import Path

from harness import battery

FIXTURE = (Path(__file__).parent / "fixtures" / "pi_stream_ok.jsonl").read_text(encoding="utf-8")


def _task(tmp_path: Path) -> battery.Task:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    solution = tmp_path / "solution"
    solution.mkdir()
    (tmp_path / "grade.sh").write_text("test -f DONE\n", encoding="utf-8")
    return battery.Task("t", "go\n", repo, tmp_path / "grade.sh", solution)


def _fake(argv, **kw):
    (Path(kw["cwd"]) / "DONE").write_text("x", encoding="utf-8")
    return subprocess.CompletedProcess(argv, 0, stdout=FIXTURE, stderr="")


def test_pi_argv_shape():
    assert battery.pi_argv("ornith-35b", "do it", Path("/a")) == [
        "pi", "--mode", "json", "--provider", "sohot", "--model", "ornith-35b",
        "--no-session", "-na", "--agent-dir", "/a", "do it",
    ]


def test_run_one_records_a_pass(tmp_path):
    out = tmp_path / "out"
    result = battery.run_one(_task(tmp_path), "m", 0, out, run=_fake)
    assert result.ok
    assert result.pi.tokens_in == 1200
    lines = (out / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["task"] == "t" and row["model"] == "m" and row["run"] == 0
    assert row["pi"]["tools"] == ["bash", "edit"]


def test_timeout_is_a_failure(tmp_path):
    out = tmp_path / "out"

    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)

    result = battery.run_one(_task(tmp_path), "m", 0, out, run=boom)
    assert not result.ok
    assert result.detail == "timeout"
    assert len((out / "results.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_pi_runs_in_the_work_copy(tmp_path):
    out = tmp_path / "out"
    seen = []

    def spy(argv, **kw):
        seen.append(kw["cwd"])
        return _fake(argv, **kw)

    task = _task(tmp_path)
    battery.run_one(task, "m", 0, out, run=spy)
    assert seen == [str(out / "work" / f"{task.id}-m-0")]


def test_failed_grade_is_not_ok(tmp_path):
    def lazy(argv, **kw):
        return subprocess.CompletedProcess(argv, 0, stdout=FIXTURE, stderr="")

    result = battery.run_one(_task(tmp_path), "m", 0, tmp_path / "out", run=lazy)
    assert not result.ok
    assert result.detail != "pass"


def test_timeout_bound_is_passed_to_pi(tmp_path, monkeypatch):
    seen = []

    def spy(argv, **kw):
        seen.append(kw["timeout"])
        return _fake(argv, **kw)

    task = _task(tmp_path)
    battery.run_one(task, "m", 0, tmp_path / "a", run=spy, timeout_s=7)
    monkeypatch.setattr(battery, "PI_RUN_S", 33.0)
    battery.run_one(task, "m", 1, tmp_path / "b", run=spy)
    assert seen == [7, 33.0]


def test_timeout_keeps_partial_stream(tmp_path):
    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1, output=FIXTURE)

    result = battery.run_one(_task(tmp_path), "m", 0, tmp_path / "out", run=boom)
    assert result.pi.tools == ["bash", "edit"]


def test_timeout_without_output_is_unsettled(tmp_path):
    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)

    result = battery.run_one(_task(tmp_path), "m", 0, tmp_path / "out", run=boom)
    assert result.pi == battery.PiRun(False, False, 0, 0, [], "timeout")


def test_results_append_across_runs(tmp_path):
    out = tmp_path / "out"
    task = _task(tmp_path)
    battery.run_one(task, "m", 0, out, run=_fake)
    battery.run_one(task, "m", 1, out, run=_fake)
    assert len((out / "results.jsonl").read_text(encoding="utf-8").splitlines()) == 2


def test_seconds_is_the_wall_time(tmp_path, monkeypatch):
    ticks = iter([10.0, 12.5])
    monkeypatch.setattr(battery.time, "monotonic", lambda: next(ticks))
    result = battery.run_one(_task(tmp_path), "m", 0, tmp_path / "out", run=_fake)
    assert result.seconds == 2.5
