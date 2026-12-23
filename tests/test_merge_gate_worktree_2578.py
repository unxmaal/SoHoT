"""A worktree add the load outlasts leaves a locked, half-made tree; the gate clears it, retries once and logs the cause. #2578."""
from __future__ import annotations

import subprocess

import pytest

from harness import deploy_guard as g
from harness import merge_gate as mg
from tests.test_merge_gate_2110 import Suite, _git, _pass, world  # noqa: F401 - the fixture

SLOW = "if [ -e \"$MARK\" ]; then cat; else : > \"$MARK\"; sleep 2; cat; fi"
ALWAYS_SLOW = "sleep 2; cat"


def _slow_checkout(world, tmp_path, smudge):
    """Every file a checkout writes goes through a filter that takes longer than the add's timeout."""
    live = world["live"]
    _git(live, "config", "filter.slow.smudge", smudge.replace("$MARK", str(tmp_path / "mark")))
    _git(live, "config", "filter.slow.clean", "cat")
    return world["pr"](7, {".gitattributes": "x filter=slow\n", "x": "x\n"})


def _tree_entries(world) -> list[str]:
    return [ln for ln in _git(world["live"], "worktree", "list", "--porcelain").splitlines() if "merge-gate" in ln or ln.startswith("locked")]


def test_a_checkout_cut_by_its_timeout_leaves_a_locked_half_made_worktree_that_clear_removes(world, tmp_path):
    commit = _slow_checkout(world, tmp_path, ALWAYS_SLOW)
    live, tree = world["live"], tmp_path / "gate" / "tree"
    _git(live, "fetch", "-q", "origin", "refs/pull/7/head")
    with pytest.raises(g.GhError) as err:
        g._git(["worktree", "add", "-q", "--detach", str(tree), commit], live, timeout=0.5)
    assert "timed out after" in str(err.value) and "'git'" not in str(err.value)
    porcelain = _git(live, "worktree", "list", "--porcelain")
    assert "locked" in porcelain and tree.exists()
    assert subprocess.run(["git", "-C", str(live), "worktree", "remove", "--force", str(tree)], capture_output=True).returncode != 0
    mg._clear(live, tree.parent)
    assert "locked" not in _git(live, "worktree", "list", "--porcelain")
    assert not tree.exists()


@pytest.mark.gauntlet("one-default-tuned-for-one-member-applied-to-all", site="harness/deploy_guard.py:_git(timeout)")
def test_the_worktree_add_and_remove_run_under_their_own_long_timeout_not_the_network_one(world, monkeypatch):
    world["pr"](7, {"x": "x\n"})
    seen = []
    real = g._git

    def spy(argv, repo=None, timeout=g.GH_TIMEOUT_S):
        seen.append((argv[0], argv[1] if len(argv) > 1 else "", timeout))
        return real(argv, repo, timeout=timeout)

    monkeypatch.setattr(g, "_git", spy)
    rows, _ = _pass(world, only=7)
    assert [r["state"] for r in rows] == ["success"]
    for verb in ("add", "remove"):
        timeouts = {t for a, v, t in seen if (a, v) == ("worktree", verb)}
        assert timeouts == {mg.WORKTREE_TIMEOUT_S}, verb
    assert mg.WORKTREE_TIMEOUT_S > 10 * g.GH_TIMEOUT_S


def test_an_add_cut_once_is_cleared_and_tried_again_and_the_tree_passes(world, tmp_path, monkeypatch):
    head = _slow_checkout(world, tmp_path, SLOW)
    monkeypatch.setattr(mg, "WORKTREE_TIMEOUT_S", 0.5)
    rows, suite = _pass(world, only=7)
    assert [r["state"] for r in rows] == ["success"]
    assert suite.ran, "the suite never ran"
    log = mg.log_path(head).read_text(encoding="utf-8")
    assert "try 1 of 2" in log and "timed out after" in log and "try 2 of 2" not in log
    assert _tree_entries(world) == []


def test_an_add_cut_twice_posts_error_and_leaves_no_locked_worktree_behind(world, tmp_path, monkeypatch):
    head = _slow_checkout(world, tmp_path, ALWAYS_SLOW)
    monkeypatch.setattr(mg, "WORKTREE_TIMEOUT_S", 0.5)
    rows, suite = _pass(world, only=7)
    assert [r["state"] for r in rows] == ["error"] and not suite.ran
    log = mg.log_path(head).read_text(encoding="utf-8")
    assert "try 1 of 2" in log and "try 2 of 2" in log
    assert "locked" not in _git(world["live"], "worktree", "list", "--porcelain")
    assert not (mg.root() / head[:12]).exists()


def test_the_log_carries_the_whole_git_stderr_while_the_status_stays_cut(world, monkeypatch):
    head = world["pr"](7, {"x": "x\n"})
    real, cause = g._git, "fatal: " + "no space left on device; " * 20

    def failing(argv, repo=None, **kw):
        if argv[:2] == ["worktree", "add"]:
            return subprocess.CompletedProcess(argv, 128, "", cause)
        return real(argv, repo, **kw)

    monkeypatch.setattr(g, "_git", failing)
    rows, _ = _pass(world, only=7)
    assert [r["state"] for r in rows] == ["error"]
    log = mg.log_path(head).read_text(encoding="utf-8")
    assert log.count(cause.strip()) == 3  # both tries and the closing line
    said = world["hub"].said(head)[-1][1]
    assert "git worktree add failed" in said and len(said) <= mg.DESCRIPTION_MAX
