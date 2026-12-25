"""A merge gate pytest step runs on a basetemp of its own under the gate's directory and leaves none behind. #2626"""
from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

from harness import merge_gate as mg
from tests import conftest


def _git(cwd, *argv):
    return subprocess.run(["git", *argv], cwd=cwd, check=True, capture_output=True, text=True, timeout=conftest.CHILD_RUN_S).stdout.strip()


@pytest.fixture
def gate(tmp_path):
    """A gate directory holding a one-commit tree and a home, as the gate lays them out."""
    tree = tmp_path / "gate" / "tree"
    (tree / ".github" / "workflows").mkdir(parents=True)
    (tree / ".github" / "workflows" / "ci.yml").write_text("x\n", encoding="utf-8")
    _git(tree, "init", "-q")
    _git(tree, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "add", ".")
    _git(tree, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "c")
    return tree


def _basetemp(env: dict) -> Path | None:
    for word in shlex.split(env.get("PYTEST_ADDOPTS", "")):
        if word.startswith("--basetemp="):
            return Path(word.split("=", 1)[1])
    return None


class Steps:
    """Records each step's basetemp, writes into it as pytest would, and ends the step as `ends` says (a rc, or 'cut')."""

    def __init__(self, ends: dict | None = None):
        self.ends, self.seen, self.live = ends or {}, {}, {}

    def __call__(self, argv, cwd, env, capture=False):
        step = mg._step_name(argv)
        path = _basetemp(env)
        self.seen[step] = path
        if path is not None:
            (path / "pytest-0").mkdir(parents=True)
            (path / "pytest-0" / "big").write_text("x", encoding="utf-8")
            self.live[step] = path.exists()
        end = self.ends.get(step, 0)
        if end == "cut":
            raise mg.StepTimeout(f"{step} timed out")
        return end, ""


def _suite(gate, steps, full):
    return mg.suite(gate, _git(gate, "rev-parse", "HEAD"), gate.parent / "home", steps, full=full)


@pytest.mark.parametrize("full", [True, False])
def test_each_pytest_step_has_its_own_basetemp_in_the_gate_directory_and_it_is_gone_after_a_pass(gate, full):
    steps = Steps()
    assert _suite(gate, steps, full)[0] == ""
    ran = [s for s in steps.seen if s in mg.PYTEST_STEPS]
    assert "make test-postgres" in ran and len(ran) >= 2
    paths = [steps.seen[s] for s in ran]
    assert len(set(paths)) == len(paths)
    for s in ran:
        assert steps.seen[s].parent == gate.parent and steps.live[s]
        assert not steps.seen[s].exists(), s
    assert all(steps.seen[s] is None for s in steps.seen if s not in mg.PYTEST_STEPS)


@pytest.mark.parametrize("step", ["make check", "make test-changed", "make test-postgres"])
def test_a_failing_pytest_step_leaves_no_basetemp(gate, step):
    steps = Steps({step: 1})
    assert _suite(gate, steps, full=step == "make check")[0] == step
    assert steps.live[step] and not steps.seen[step].exists()


@pytest.mark.parametrize("step", ["make check", "make test-changed", "make test-postgres"])
def test_a_pytest_step_cut_for_time_leaves_no_basetemp(gate, step):
    steps = Steps({step: "cut"})
    with pytest.raises(mg.StepTimeout):
        _suite(gate, steps, full=step == "make check")
    assert steps.live[step] and not steps.seen[step].exists()


def test_a_step_killed_at_its_budget_leaves_no_basetemp(gate, tmp_path, monkeypatch):
    """The real runner: the fake make writes into the basetemp it was given and sleeps past the budget."""
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "make").write_text(
        '#!/bin/sh\ncase "$*" in *test-changed*) ;; *) exit 0;; esac\n'
        'dir=$(printf %s "$PYTEST_ADDOPTS" | sed -n "s/.*--basetemp=\\([^ ]*\\).*/\\1/p")\nmkdir -p "$dir/pytest-0" && echo x > "$dir/pytest-0/big"\n'
        f'sleep {int(conftest.CHILD_RUN_S)}\n', encoding="utf-8")
    (fake / "make").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    monkeypatch.setattr(mg, "STEP_TIMEOUT_S", 0.5)
    with pytest.raises(mg.StepTimeout):
        mg.suite(gate, _git(gate, "rev-parse", "HEAD"), gate.parent / "home", log=gate.parent / "log", full=False)
    assert "timed out" in (gate.parent / "log").read_text(encoding="utf-8")
    assert not (gate.parent / "pytest-test-changed").exists()


def test_a_basetemp_a_killed_step_left_is_cleared_before_the_next_step_uses_the_name(gate):
    stale = gate.parent / "pytest-check"
    (stale / "pytest-0").mkdir(parents=True)
    seen = {}

    def steps(argv, cwd, env, capture=False):
        if mg._step_name(argv) == "make check":
            seen["stale"] = stale.exists()
        return 0, ""

    _suite(gate, steps, full=True)
    assert seen == {"stale": False}


def test_the_options_already_set_are_kept_ahead_of_the_basetemp(gate, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "--durations=5")
    got = {}

    def steps(argv, cwd, env, capture=False):
        got.setdefault(mg._step_name(argv), env.get("PYTEST_ADDOPTS", ""))
        return 0, ""

    mg.suite(gate, _git(gate, "rev-parse", "HEAD"), gate.parent / "home", steps, full=True)
    assert got["make check"].startswith("--durations=5 --basetemp=")


def test_a_pytest_a_test_starts_does_not_inherit_the_gates_basetemp():
    kept = conftest._for_children("--durations=5 --basetemp=/gate/pytest-check -x")
    assert kept == "--durations=5 -x"
