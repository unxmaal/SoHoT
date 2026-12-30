from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from harness import cli, paths
from harness.commands import battery as battery_cmd


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    for tid in ("t1", "t2"):
        d = root / tid
        (d / "repo").mkdir(parents=True)
        (d / "repo" / "a.txt").write_text("a\n", encoding="utf-8")
        (d / "solution").mkdir()
        (d / "prompt.txt").write_text(f"do {tid}\n", encoding="utf-8")
        (d / "grade.sh").write_text("test -f DONE\n", encoding="utf-8")
    return root


def _fake(argv, **kw):
    (Path(kw["cwd"]) / "DONE").write_text("x", encoding="utf-8")
    return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


def _run(monkeypatch, root, *extra):
    monkeypatch.setattr(battery_cmd, "runner", _fake)
    return cli.main(["battery", "run", "--model", "m", "--root", str(root), *extra])


def _results() -> list[Path]:
    return list((paths.home() / "out" / "battery").glob("*/results.jsonl"))


def test_run_writes_k_results_per_task(tmp_path, monkeypatch):
    assert _run(monkeypatch, _root(tmp_path), "--k", "3") == 0
    files = _results()
    assert len(files) == 1
    assert len(files[0].read_text(encoding="utf-8").splitlines()) == 6


def test_report_prints_one_row_per_model(tmp_path, monkeypatch, capsys):
    assert _run(monkeypatch, _root(tmp_path), "--k", "3") == 0
    capsys.readouterr()
    assert cli.main(["battery", "report", str(paths.home() / "out" / "battery")]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["model", "tasks", "passed", "adequate"]
    rows = [ln for ln in lines if ln.startswith("m") and ln.endswith("no")]
    assert len(rows) == 1


def test_unknown_task_exits_2(tmp_path, monkeypatch):
    assert _run(monkeypatch, _root(tmp_path), "--task", "nope") == 2
    assert _results() == []


def test_report_says_yes_when_the_bar_is_met(tmp_path, monkeypatch, capsys):
    root = _root(tmp_path)
    for n in range(3, 7):
        shutil.copytree(root / "t1", root / f"t{n}")
    assert _run(monkeypatch, root, "--k", "3") == 0
    assert capsys.readouterr().out.splitlines()[0] == "t1 run 0: ok pass"
    assert cli.main(["battery", "report", str(paths.home() / "out" / "battery")]) == 0
    rows = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("m") and not ln.startswith("model")]
    assert rows == ["m  6  6  yes"]


def test_run_prints_a_line_per_run_with_the_verdict(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(battery_cmd, "runner", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout="", stderr=""))
    assert cli.main(["battery", "run", "--model", "m", "--root", str(_root(tmp_path)), "--task", "t1", "--k", "2"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [ln.split(" ")[:4] for ln in lines[:2]] == [["t1", "run", "0:", "FAIL"], ["t1", "run", "1:", "FAIL"]]
