"""pi agent battery: fixture tasks run by pi on each agent model, graded by outside checks (#soh-os1.57)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

PI_RUN_S = 900.0

GRADE_S = 300.0

ADEQUATE = {"ornith-35b": 8, "*": 6}
K = 3
AGENT_DIR = Path.home() / ".pi" / "agent"


@dataclass(frozen=True)
class Task:
    id: str
    prompt: str
    repo: Path
    grader: Path
    solution: Path


@dataclass
class PiRun:
    settled: bool
    aborted: bool
    tokens_in: int
    tokens_out: int
    tools: list[str]
    error: str


@dataclass
class Result:
    task: str
    model: str
    run: int
    ok: bool
    detail: str
    seconds: float
    pi: PiRun


def load_tasks(root: Path) -> list[Task]:
    if not root.is_dir():
        return []
    tasks = []
    for d in root.iterdir():
        if not d.is_dir() or not (d / "prompt.txt").is_file() or not (d / "grade.sh").is_file():
            continue
        if not (d / "repo").is_dir() or not (d / "solution").is_dir():
            continue
        prompt = (d / "prompt.txt").read_bytes().decode()
        tasks.append(Task(id=d.name, prompt=prompt, repo=d / "repo", grader=d / "grade.sh", solution=d / "solution"))
    return sorted(tasks, key=lambda t: t.id)


def prepare(task: Task, work: Path) -> Path:
    shutil.copytree(task.repo, work)
    git = ["git", "-c", "user.name=battery", "-c", "user.email=battery@localhost"]
    subprocess.run([*git, "init", "-q"], cwd=work, check=True)
    names = subprocess.run([*git, "ls-files", "--others"], cwd=work, check=True, capture_output=True, text=True)
    files = [n for n in names.stdout.splitlines() if n]
    if files:
        subprocess.run([*git, "add", "--", *files], cwd=work, check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "fixture"], cwd=work, check=True)
    return work


def grade(task: Task, work: Path, run=None) -> tuple[bool, str]:
    run = run or subprocess.run
    try:
        proc = run(
            ["bash", str(task.grader)],
            cwd=str(work),
            env={**os.environ, "PYTHON": sys.executable},
            capture_output=True,
            text=True,
            timeout=GRADE_S,
        )
    except subprocess.TimeoutExpired:
        return False, "timeout"
    if proc.returncode == 0:
        return True, "pass"
    return False, ((proc.stdout or "") + (proc.stderr or ""))[-200:]


def pi_argv(model: str, prompt: str, agent_dir: Path) -> list[str]:
    raise NotImplementedError


def task_passes(results: list[Result]) -> bool:
    raise NotImplementedError


def adequate(model: str, passed: int) -> bool:
    raise NotImplementedError


def summarize(results) -> list[dict]:
    raise NotImplementedError


def separates(rates: dict[str, float]) -> bool:
    raise NotImplementedError


def parse_pi_stream(lines: Iterable[str]) -> PiRun:
    settled = aborted = False
    tokens_in = tokens_out = 0
    tools: list[str] = []
    last_error = ""
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        kind = ev.get("type")
        if kind == "tool_execution_start":
            tools.append(ev.get("toolName", ""))
        elif kind == "message_end":
            msg = ev.get("message")
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            usage = msg.get("usage") or {}
            tokens_in += usage.get("input", 0)
            tokens_out += usage.get("output", 0)
            if msg.get("stopReason") == "error":
                last_error = msg.get("errorMessage", "")
        elif kind == "agent_settled":
            settled = True
            aborted = bool(ev.get("aborted", False))
    error = last_error if settled else "no agent_settled"
    return PiRun(settled, aborted, tokens_in, tokens_out, tools, error)
