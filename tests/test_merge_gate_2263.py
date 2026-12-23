"""The gate fails fast, tests a pull request on the tests its changes reach, tests main's tip whole, and a --pr call returns inside an agent's tool limit. #2263."""
from __future__ import annotations

import argparse
import json

import pytest

from harness import deploy_guard as g
from harness import merge_gate as mg
from harness.commands import merge_gate as cmd
from tests.test_merge_gate_2110 import Suite, _pass, world  # noqa: F401 - the fixture


class Scoped(Suite):
    """A suite whose test-changed step leaves the selection file scope leaves when it chose a subset."""

    def __init__(self, selected: bool = True, **kw):
        super().__init__(**kw)
        self.selected = selected

    def __call__(self, argv, cwd, env, capture=False):
        if "test-changed" in argv[-2:] or any("test-changed" in a for a in argv):
            (cwd / ".logs").mkdir(exist_ok=True)
            chosen = cwd / ".logs" / "changed-tests.txt"
            chosen.unlink(missing_ok=True)
            if self.selected:
                chosen.write_text("tests/test_x.py\n", encoding="utf-8")
        return super().__call__(argv, cwd, env, capture)


def test_a_tree_the_registration_ratchets_refuse_runs_nothing_else(world):
    world["pr"](7, {"x": "x\n"})
    rows, suite = _pass(world, Suite(fails="precheck"), only=7)
    assert suite.ran == ["make PYTEST_N=6 precheck"] and rows[0]["state"] == mg.FAILURE
    assert world["hub"].said(rows[0]["head"])[-1][1].split(": ", 1)[1].startswith("make precheck failed")


def test_a_pull_request_runs_the_tests_its_changes_reach_and_its_verdict_says_so(world):
    head = world["pr"](7, {"x": "x\n"})
    rows, suite = _pass(world, Scoped(), only=7)
    assert not any(step.endswith(" check") for step in suite.ran)
    assert f"make PYTEST_N=6 test-changed BASE={world['base']}" in suite.ran
    assert world["hub"].said(head)[-1][1].endswith(f"passed {g.CHANGED_NOTE}") and rows[0]["state"] == mg.SUCCESS


def test_a_selection_that_fell_back_to_the_whole_suite_is_a_whole_suite_verdict(world):
    head = world["pr"](7, {"x": "x\n"})
    _pass(world, Scoped(selected=False), only=7)
    assert world["hub"].said(head)[-1][1].endswith(": passed")


def test_main_s_tip_runs_the_whole_suite_after_the_pull_requests_and_says_passed(world):
    head = world["pr"](7, {"x": "x\n"})
    rows, suite = _pass(world, Scoped())
    assert [r["pr"] and r["pr"]["number"] for r in rows] == [7, None]
    assert "make PYTEST_N=6 check" in suite.ran and suite.ran.index("make PYTEST_N=6 check") > suite.ran.index("make lint")
    assert world["hub"].said(rows[1]["head"])[-1][1].endswith(": passed")
    assert world["hub"].said(head)[-1][1].endswith(g.CHANGED_NOTE)


def test_a_changed_tests_verdict_does_not_let_main_s_tree_deploy_but_the_whole_suite_does(world):
    world["pr"](7, {"x": "x\n"}, world["base"])
    _pass(world, Scoped(), only=7)
    sha = world["squash"]("add x (#7)", {"x": "x\n"})
    assert g.gated(sha, world["hub"], repo=world["live"])[0] == g.NONE
    assert g.judge(sha, world["hub"], repo=world["live"])[0] is False
    world["hub"].statuses.setdefault(sha, []).insert(0, {"state": "success", "context": g.GATE,
                                                         "description": f"{g.stamp(world['tree'](sha))} on 0123456789ab: passed"})
    assert g.gated(sha, world["hub"], repo=world["live"])[0] == g.PASSED


def test_each_step_logs_how_long_it_took(world):
    log = mg.log_path(world["pr"](7, {"x": "x\n"}))
    rc, _ = mg._run(["python3", "-c", "pass"], world["live"], {}, log=log)
    assert rc == 0 and "-> rc 0 in " in log.read_text(encoding="utf-8")


def test_a_pass_records_what_a_tree_took_and_the_eta_is_that_median_times_the_trees_ahead(world):
    assert mg.eta(2) == 3 * mg.GUESS_TREE_S
    world["pr"](7, {"x": "x\n"})
    _pass(world, Scoped(), only=7)
    assert len(mg.timings()) == 1
    mg._timed(100)
    mg._timed(300)
    assert mg.eta(1) == 2 * sorted(mg.timings())[1]


def test_a_pull_request_waiting_behind_another_is_told_its_place(world, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-28T08:00:00Z")
    world["pr"](7, {"a7": "1\n"}, world["base"])
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-28T09:00:00Z")
    world["pr"](8, {"a8": "1\n"}, world["base"])
    assert mg.position(world["live"], 8, world["hub"])["ahead"] == 1
    assert mg.position(world["live"], 7, world["hub"])["ahead"] == 0
    assert mg.position(world["live"], 99, world["hub"]) is None


def test_a_call_with_no_verdict_inside_its_wait_returns_the_queue_place_and_exit_75(world, monkeypatch, capsys):
    world["pr"](7, {"x": "x\n"})
    started = []
    monkeypatch.setattr(mg, "start", lambda repo: started.append(repo) or True)
    monkeypatch.setattr(g, "_gh", lambda argv, cwd=None: world["hub"](argv))
    monkeypatch.setattr(mg, "VERDICT_POLL_S", 0.0)
    rc = cmd.cmd_merge_gate(argparse.Namespace(pr=7, repo=str(world["live"]), wait=0.0, again=False, queue=False,
                                               foreground=False, stats=False, last=30, first=False))
    out = capsys.readouterr().out
    assert rc == mg.STILL_QUEUED and started and "0 tree(s) ahead" in out and "--pr 7" in out


def test_a_call_returns_the_verdict_an_earlier_pass_posted(world, monkeypatch, capsys):
    head = world["pr"](7, {"x": "x\n"})
    _pass(world, Scoped(), only=7)
    monkeypatch.setattr(mg, "start", lambda repo: False)
    monkeypatch.setattr(g, "_gh", lambda argv, cwd=None: world["hub"](argv))
    rc = cmd.cmd_merge_gate(argparse.Namespace(pr=7, repo=str(world["live"]), wait=0.0, again=False, queue=False,
                                               foreground=False, stats=False, last=30, first=False))
    assert rc == 0 and f"#7 {head[:12]}" in capsys.readouterr().out


def test_start_leaves_a_held_lock_alone(world, monkeypatch):
    monkeypatch.setattr(mg, "_holder", lambda: True)
    assert mg.start(world["live"]) is False


def test_the_stats_read_commit_to_verdict_and_trees_per_head_from_the_statuses():
    def at(m):
        return f"2026-12-01T{10 + m // 60:02d}:{m % 60:02d}:00Z"
    rows = {"a": [("pending", at(5), "tree x on b: running"), ("success", at(20), "tree x on b: passed")],
            "b": [("pending", at(10), "tree y on b: running"), ("failure", at(25), "tree y on b: m failed"),
                  ("pending", at(30), "tree z on c: running"), ("success", at(50), "tree z on c: passed")]}
    prs = [{"number": 1, "headRefOid": "a", "commits": [{"committedDate": at(0)}]},
           {"number": 2, "headRefOid": "b", "commits": [{"committedDate": at(0)}]}]

    def gh(argv):
        if argv[0] == "pr":
            return json.dumps(prs)
        sha = argv[1].split("/commits/")[1].split("/")[0]
        return json.dumps([{"state": s, "context": mg.CONTEXT, "created_at": t, "description": d} for s, t, d in rows[sha]])
    got = mg.stats(gh)
    assert got["prs"] == 2 and got["commit_to_verdict_s"] == 3000 and got["commit_to_verdict_max_s"] == 3000
    assert got["heads_tested_more_than_once"] == 1 and got["tree_run_s"] == 2400 and got["verdicts_per_hour"] == 4.0


class _Clock:
    """A clock only sleeping moves; more than `cap` sleeps means the loop under test has no end."""

    def __init__(self, cap: int = 50):
        self.now, self.sleeps, self.cap = 0.0, 0, cap

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        assert self.sleeps <= self.cap, "the wait never ended"
        self.now += seconds


@pytest.mark.gauntlet("a-wait-with-no-deadline-owner-or-end-state", site="harness/merge_gate.py:await_verdict")
def test_a_call_waits_its_wait_and_no_longer_for_a_verdict_that_never_comes(monkeypatch):
    seen = _Clock()
    monkeypatch.setattr(mg, "_recorded", lambda *a: [])
    got = mg.await_verdict(None, 7, 100.0, None, lambda m: None, sleep=seen.sleep, clock=seen.clock)
    assert got is None and seen.now >= 100.0 and seen.sleeps == int(100 / mg.VERDICT_POLL_S)


@pytest.mark.gauntlet("a-wait-with-no-deadline-owner-or-end-state", site="harness/merge_gate.py:await_verdict")
def test_a_call_returns_the_verdict_the_moment_a_poll_finds_it(monkeypatch):
    seen, polls = _Clock(), []
    monkeypatch.setattr(mg, "_recorded", lambda *a: polls.append(1) or ([{"state": "success"}] if len(polls) == 3 else []))
    got = mg.await_verdict(None, 7, 1000.0, None, lambda m: None, sleep=seen.sleep, clock=seen.clock)
    assert got == {"state": "success"} and seen.sleeps == 2


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/merge_gate.py:_timed")
def test_the_recorded_times_keep_only_the_last_trees_so_an_old_speed_ages_out(world):
    for n in range(mg.TIMES_KEPT + 3):
        mg._timed(n * 10)
    assert mg.timings() == [n * 10 for n in range(3, mg.TIMES_KEPT + 3)]


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/merge_gate.py:timings:except")
def test_unreadable_times_estimate_from_the_guess_and_the_next_tree_rewrites_them(world):
    assert mg.timings() == []
    for junk in ("{not json", '{"a": 1}', ""):
        mg._times_path().write_text(junk, encoding="utf-8")
        assert mg.timings() == [] and mg.eta(1) == 2 * mg.GUESS_TREE_S
    mg._times_path().write_bytes(b"\xff\xfe")
    mg._timed(90)
    assert mg.timings() == [90.0]


@pytest.mark.gauntlet("a-decision-read-back-out-of-a-sentence-the-code-wrote", site="harness/deploy_guard.py:gated:said")
def test_a_status_naming_a_longer_tree_than_the_one_asked_about_is_not_that_trees_verdict(world):
    head = world["pr"](7, {"x": "x\n"})
    sha = world["squash"]("add x (#7)", {"x": "x\n"})
    tree = world["tree"](sha)
    world["hub"].stamp(head, "success", tree + "0")
    assert g.gated(sha, world["hub"], world["live"])[0] == g.NONE
    world["hub"].stamp(head, "success", tree)
    assert g.gated(sha, world["hub"], world["live"])[0] == g.PASSED


def _args(repo, **kw):
    return argparse.Namespace(**{"pr": None, "repo": str(repo), "wait": 0.0, "again": False, "queue": False,
                                 "foreground": False, "stats": False, "last": 30, "first": False, **kw})


@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="harness/commands/merge_gate.py:cmd_merge_gate:_gh")
def test_the_stats_ask_github_from_the_repo_named_not_the_live_deploy(world, monkeypatch):
    cwds = []
    monkeypatch.setattr(g, "_gh", lambda argv, cwd=None: cwds.append(cwd) or "")
    monkeypatch.setattr(mg, "stats", lambda gh, last: (gh(["pr", "list"]), {})[1])
    assert cmd.cmd_merge_gate(_args(world["work"], stats=True)) == 0
    assert cwds == [str(world["work"])]


@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="harness/commands/merge_gate.py:_await:_gh")
def test_a_call_waiting_on_a_verdict_asks_github_from_the_repo_named(world, monkeypatch):
    cwds = []
    monkeypatch.setattr(g, "_gh", lambda argv, cwd=None: cwds.append(cwd) or "")
    monkeypatch.setattr(mg, "start", lambda repo: False)
    monkeypatch.setattr(mg, "await_verdict", lambda repo, pr, wait, gh, say: (gh(["pr", "list"]), None)[1])
    monkeypatch.setattr(mg, "position", lambda repo, pr, gh: (gh(["pr", "list"]), None)[1])
    cmd.cmd_merge_gate(_args(world["work"], pr=7))
    assert cwds == [str(world["work"])] * 2
