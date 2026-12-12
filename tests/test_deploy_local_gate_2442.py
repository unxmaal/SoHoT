"""Deploys wait only for the local gate, never for hosted check-macos. #2442."""
from __future__ import annotations

import json
import subprocess

import pytest

from harness import deploy
from harness import deploy_guard as g


def _git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def world(tmp_path):
    """origin main, the deploy checkout at the live commit, and one new main commit whose subject names no PR."""
    origin, link, other = tmp_path / "origin.git", tmp_path / "deploy", tmp_path / "other"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    for d in (link, other):
        subprocess.run(["git", "clone", "-q", str(origin), str(d)], check=True)
        _git(d, "config", "user.email", "t@example.invalid")
        _git(d, "config", "user.name", "t")
    _git(other, "commit", "-q", "--allow-empty", "-m", "live")
    _git(other, "push", "-q", "origin", "HEAD:main")
    _git(link, "pull", "-q", "origin", "main")
    _git(other, "commit", "-q", "--allow-empty", "-m", "tip")
    _git(other, "push", "-q", "origin", "HEAD:main")
    _git(link, "fetch", "-q", "origin")
    sha = _git(other, "rev-parse", "HEAD")
    return {"link": link, "sha": sha, "tree": _git(other, "rev-parse", "HEAD^{tree}")}


class Hub:
    """gh over main's commit statuses; a check-run or workflow-run question fails the test, the run being in progress or absent."""

    def __init__(self, world, state=None):
        self.world, self.state, self.asked = world, state, []

    def __call__(self, argv):
        self.asked.append(argv)
        assert argv[0] == "api" and "/statuses" in argv[1], f"asked GitHub's check runs: {argv}"
        if self.state is None:
            return "[]"
        return json.dumps([{"context": g.GATE, "state": self.state, "description": g.stamp(self.world["tree"])}])


def test_main_whose_local_gate_passed_deploys_though_hosted_check_macos_is_still_in_progress(world):
    hub = Hub(world, "success")
    ok, why, by = g.judge(world["sha"], gh=hub, repo=world["link"])
    assert ok and by == g.BY_GATE, why
    assert all(a[0] == "api" for a in hub.asked)


def test_the_poll_queues_main_on_the_local_gate_alone(world):
    hub = Hub(world, "success")
    got = deploy.poll(src=world["link"], green=lambda s: g.judge(s, gh=hub, repo=world["link"]),
                      alert=lambda m: None, environ={})
    assert got["queued"]["output"] == world["sha"], got["why"]


@pytest.mark.parametrize("state", [None, "pending"])
def test_main_with_no_local_gate_verdict_waits_for_the_local_gate_and_asks_no_check_run(world, state):
    hub = Hub(world, state)
    got = deploy.poll(src=world["link"], green=lambda s: g.judge(s, gh=hub, repo=world["link"]),
                      alert=lambda m: None, environ={})
    assert got["queued"] is None
    assert "waiting for the local gate" in got["why"] and "check-macos" not in got["why"]
    assert hub.asked and all(a[0] == "api" for a in hub.asked)


def test_a_failed_local_gate_refuses_whatever_hosted_runs_would_say(world):
    ok, why, _ = g.judge(world["sha"], gh=Hub(world, "failure"), repo=world["link"])
    assert not ok and "failure" in why


def test_a_status_on_main_itself_needs_no_pull_request_fetch(world):
    def git(argv, repo=None):
        assert argv[0] not in ("fetch", "log"), argv
        return subprocess.run(["git", "-C", str(world["link"]), *argv], capture_output=True, text=True)
    ok, why, _ = g.judge(world["sha"], gh=Hub(world, "success"), repo=world["link"], git=git)
    assert ok, why


def test_the_guard_no_longer_knows_hosted_check_runs():
    for name in ("own", "twin", "_scan", "JOB", "WORKFLOW", "BY_PR", "BY_MAIN"):
        assert not hasattr(g, name), name
    assert not hasattr(deploy, "confirm") and not hasattr(deploy, "_borrowed")
