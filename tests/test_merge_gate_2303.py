"""Main's tip always gets a final local-gate status: tested within a stated time, or closed naming the commit that replaced it (#2303)."""
from __future__ import annotations

import pytest

from harness import job_release
from harness import merge_gate as mg
from tests.test_merge_gate_2110 import Suite, _git, _pass, world  # noqa: F401 - the fixture


def _kinds(rows) -> list[str]:
    return ["main" if r["pr"] is None else f"#{r['pr']['number']}" for r in rows]


def test_main_tip_waits_behind_the_pull_requests_until_it_is_old_enough(world):
    world["pr"](7, {"a7": "1\n"}, world["base"])
    rows, _ = _pass(world)
    assert _kinds(rows) == ["#7", "main"]


def test_main_tip_older_than_the_wait_is_tested_before_the_pull_requests(world, monkeypatch):
    monkeypatch.setattr(mg, "MAIN_WAIT_S", 0.0)
    world["pr"](7, {"a7": "1\n"}, world["base"])
    world["pr"](8, {"a8": "1\n"}, world["base"])
    rows, _ = _pass(world)
    assert _kinds(rows)[0] == "main" and sorted(_kinds(rows)[1:]) == ["#7", "#8"]


def test_a_main_commit_replaced_before_it_was_tested_gets_a_final_status_naming_the_replacement(world):
    world["pr"](7, {"a7": "1\n"}, world["base"])
    old = mg._out(world["live"], "rev-parse", "origin/main")
    new = []

    class Moves(Suite):
        def __call__(self, argv, cwd, env, capture=False):
            if not new:
                new.append(world["squash"]("another change", {"z": "z\n"}))
            return super().__call__(argv, cwd, env, capture)

    rows, _ = _pass(world, Moves())
    said = world["hub"].said(old)
    assert [s for s, _ in said] == ["pending", "error"], said
    assert "superseded" in said[1][1] and new[0][:12] in said[1][1]
    assert "main" in _kinds(rows) and world["hub"].said(new[0])[-1][0] == "success"
    assert old not in mg.opened()


def test_no_row_of_pending_statuses_is_left_without_a_final_one_after_a_pass(world):
    world["pr"](7, {"a7": "1\n"}, world["base"])
    _pass(world)
    assert mg.opened() == {}


def test_a_pass_started_from_a_release_a_deploy_replaced_leaves_the_rest_to_a_new_one(world, monkeypatch):
    world["pr"](7, {"a7": "1\n"}, world["base"])
    monkeypatch.setattr(job_release, "here", lambda: "releases/200")
    monkeypatch.setattr(job_release, "target", lambda: "releases/201")
    rows, suite = _pass(world)
    assert rows == [] and suite.ran == []
    assert mg._again_path().exists()
    assert mg._holder() is False


def test_a_pass_from_the_current_release_keeps_going(world, monkeypatch):
    world["pr"](7, {"a7": "1\n"}, world["base"])
    monkeypatch.setattr(job_release, "here", lambda: "releases/201")
    monkeypatch.setattr(job_release, "target", lambda: "releases/201")
    rows, _ = _pass(world)
    assert _kinds(rows) == ["#7", "main"]


def test_a_pull_request_pushed_to_during_a_pass_has_its_old_head_closed_and_its_new_head_tested(world):
    old = world["pr"](7, {"a7": "1\n"}, world["base"])
    world["pr"](8, {"a8": "1\n"}, world["base"])
    moved = []

    class Pushes(Suite):
        def __call__(self, argv, cwd, env, capture=False):
            if not moved:
                new = world["pr"](99, {"a8": "2\n"}, world["base"])
                world["hub"].prs[:] = [p for p in world["hub"].prs if p["number"] != 99]
                _git(world["work"], "push", "-q", "-f", "origin", f"{new}:refs/pull/8/head")
                next(p for p in world["hub"].prs if p["number"] == 8)["headRefOid"] = new
                moved.append(new)
            return super().__call__(argv, cwd, env, capture)

    rows, _ = _pass(world, Pushes())
    heads = [r["head"] for r in rows]
    assert moved[0] in heads
    stale = [h for h in world["hub"].statuses if h not in heads and h != old]
    assert stale and all(world["hub"].said(h)[-1][0] == "error" for h in stale)
    assert mg.opened() == {}
