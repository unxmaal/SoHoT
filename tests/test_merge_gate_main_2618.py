"""`soh merge-gate --main` tests main's tip alone, waits for the lock like --pr, and a lock that stayed held is an error, not "nothing to test". #2618."""
from __future__ import annotations

import argparse

import pytest

from harness import merge_gate as mg
from harness.commands import merge_gate as cmd
from tests.test_merge_gate_2110 import Suite, _pass, world  # noqa: F401 - the fixture
from tests.test_merge_gate_2206 import Clock, held  # noqa: F401 - the fixture


def _ns(**kw):
    ns = dict(pr=None, main=False, repo="x", again=False, queue=False, wait=None, foreground=False, stats=False, last=30, first=False)
    return argparse.Namespace(**{**ns, **kw})


def test_main_alone_tests_main_and_no_open_pull_request(world):
    world["pr"](7, {"x": "x\n"})
    rows, suite = _pass(world, main_only=True)
    assert [r["pr"] for r in rows] == [None] and suite.ran
    assert not world["hub"].said(world["hub"].prs[0]["headRefOid"]), "an open pull request got no status from a --main pass"


def test_main_again_retests_a_tip_that_has_its_verdict_and_main_without_again_does_not(world):
    world["pr"](7, {"x": "x\n"})
    _pass(world, main_only=True)
    rows, suite = _pass(world, main_only=True)
    assert rows == [] and suite.ran == []
    rows, suite = _pass(world, main_only=True, again=True)
    assert [r["pr"] for r in rows] == [None] and suite.ran


def test_a_main_pass_leaves_the_pending_statuses_of_open_pull_requests_alone(world):
    head = world["pr"](7, {"x": "x\n"})
    world["hub"].stamp(head, "pending", "queued")
    _pass(world, main_only=True)
    assert world["hub"].said(head)[-1][0] == "pending"


def test_a_strict_pass_that_finds_the_lock_held_for_its_whole_wait_raises_and_tests_nothing(world, held):
    world["pr"](7, {"x": "x\n"})
    clock = Clock()
    suite = Suite()
    with pytest.raises(mg.LockHeld, match="holds the lock"):
        mg.run_pass(world["live"], gh=world["hub"], run=suite, say=lambda m: None, wait=12, sleep=clock.sleep, clock=clock,
                    main_only=True, strict=True)
    assert suite.ran == [] and clock.slept == 3


def test_a_main_pass_waits_for_the_holder_then_tests_main(world, held):
    clock = Clock(lambda n: held() if n == 2 else None)
    said = []
    suite = Suite()
    rows = mg.run_pass(world["live"], gh=world["hub"], run=suite, say=said.append, wait=60, sleep=clock.sleep, clock=clock,
                       main_only=True, strict=True)
    assert [r["pr"] for r in rows] == [None] and suite.ran and any("waiting" in m for m in said)


def test_the_command_main_and_again_wait_and_a_held_lock_exits_nonzero_saying_so(monkeypatch, capsys):
    seen = {}

    def fake(repo, **kw):
        seen.update(kw)
        return []

    monkeypatch.setattr(mg, "run_pass", fake)
    assert cmd.cmd_merge_gate(_ns(main=True)) == 0
    assert seen["main_only"] is True and seen["wait"] == mg.WAIT_S and seen["strict"] is True
    assert "main's tip has its verdict" in capsys.readouterr().out
    assert cmd.cmd_merge_gate(_ns(again=True)) == 0 and seen["wait"] == mg.WAIT_S and seen["main_only"] is False
    assert cmd.cmd_merge_gate(_ns()) == 0 and seen["wait"] == 0.0 and seen["strict"] is False

    def held_out(repo, **kw):
        raise mg.LockHeld("another merge gate pass holds the lock and did not let go within 5 s: nothing was tested")

    monkeypatch.setattr(mg, "run_pass", held_out)
    capsys.readouterr()
    assert cmd.cmd_merge_gate(_ns(again=True, wait=5.0)) != 0
    assert "holds the lock" in capsys.readouterr().err


def test_main_with_pr_is_refused(capsys):
    assert cmd.cmd_merge_gate(_ns(main=True, pr=7)) != 0
