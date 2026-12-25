"""plan() reads named refs, never FETCH_HEAD, so a concurrent fetch of another pull request's head cannot become a base. #2627."""
from __future__ import annotations

import subprocess

import pytest

from harness import deploy_guard as g
from harness import merge_gate as mg
from tests import conftest
from tests.test_merge_gate_2110 import Suite, _git, _pass, world  # noqa: F401 - the fixture


def _fetch_other(live, n: int) -> None:
    subprocess.run(["git", "-C", str(live), "fetch", "-q", "--no-tags", "origin", f"refs/pull/{n}/head"],
                   check=True, capture_output=True, timeout=conftest.CHILD_RUN_S)


def _main_fetch(argv) -> bool:
    return argv[:1] == ("fetch",) and argv[-1].split(":")[0].removeprefix("+refs/heads/") == "main"


def _race(monkeypatch, live, other: int):
    real = mg._out

    def out(repo, *argv, **kw):
        got = real(repo, *argv, **kw)
        if _main_fetch(argv):
            _fetch_other(live, other)
        return got
    monkeypatch.setattr(mg, "_out", out)


def test_a_fetch_of_another_pull_request_between_the_two_fetches_leaves_main_as_the_base(world, monkeypatch):
    world["pr"](7, {"x": "x\n"})
    other = world["pr"](8, {"y": "y\n"}, on=world["base"])
    main = _git(world["live"], "rev-parse", "origin/main")
    _race(monkeypatch, world["live"], 8)
    item = mg.plan(world["live"], world["hub"].prs[0], world["hub"])
    assert item["base"] == main != other


def test_two_plans_racing_each_get_main_as_their_base(world, monkeypatch):
    world["pr"](7, {"x": "x\n"})
    world["pr"](8, {"y": "y\n"}, on=world["base"])
    main = _git(world["live"], "rev-parse", "origin/main")
    real, seen = mg._out, []

    def out(repo, *argv, **kw):
        got = real(repo, *argv, **kw)
        if _main_fetch(argv) and not seen:
            seen.append(None)
            seen[0] = mg.plan(world["live"], world["hub"].prs[1], world["hub"])
        return got
    monkeypatch.setattr(mg, "_out", out)
    first = mg.plan(world["live"], world["hub"].prs[0], world["hub"])
    assert first["base"] == main and seen[0]["base"] == main


def test_the_deploy_guard_reads_the_pull_request_head_it_fetched_not_fetch_head(world, monkeypatch):
    head = world["pr"](7, {"x": "x\n"})
    world["pr"](8, {"y": "y\n"}, on=world["base"])
    sha = world["squash"]("squash (#7)", {"x": "x\n"})
    real, asked = g._git, []

    def git(argv, repo=None, **kw):
        got = real(argv, repo, **kw)
        if argv[:1] == ["fetch"]:
            _fetch_other(world["live"], 8)
        return got

    def gh(argv):
        asked.append(argv[1].split("/")[4])
        return "[]"
    monkeypatch.setattr(g, "_git", git)
    g.gated(sha, gh, world["live"])
    assert head in asked


def test_a_planned_tree_whose_base_is_not_on_mains_fetched_tip_is_refused_before_testing(world):
    head = world["pr"](7, {"x": "x\n"})
    other = world["pr"](8, {"y": "y\n"}, on=world["base"])
    _fetch_other(world["live"], 8)
    item = mg.plan(world["live"], world["hub"].prs[0], world["hub"])
    suite = Suite()
    with pytest.raises(mg.GateError, match="not on main"):
        mg.tested(world["live"], {**item, "base": other, "head": head}, suite)
    assert suite.ran == []
