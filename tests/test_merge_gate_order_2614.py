"""The order of the merge gate: a requested pull request, the one that fixes a red main, and the shortest selection go first; nothing starves (#2614)."""
from __future__ import annotations

import argparse
import time

import pytest

from harness import deploy_guard as g
from harness import merge_gate as mg
from harness.commands import merge_gate as cmd
from tests.test_merge_gate_2110 import Suite, _pass, world  # noqa: F401 - the fixture
from tests.test_merge_gate_2263 import _args


_REAL_SELECTED = mg.selected


def _kinds(rows) -> list[str]:
    return ["main" if r["pr"] is None else f"#{r['pr']['number']}" for r in rows]


def _said(world, **kw):
    said: list[str] = []
    rows = mg.run_pass(world["live"], gh=world["hub"], run=Suite(), say=said.append, **kw)
    return _kinds(rows), said


def _old_then_new(world, monkeypatch, old_files=None, new_files=None):
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-28T08:00:00Z")
    world["pr"](7, old_files or {"a7": "1\n"}, world["base"])
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-28T09:00:00Z")
    world["pr"](8, new_files or {"a8": "1\n"}, world["base"])


def _item(number, since, size=None, **more):
    return {"pr": {"number": number}, "since": since, "size": size, **more}


# --- a pull request asked for first ---

def test_without_a_request_the_longest_waiting_pull_request_goes_first(world, monkeypatch):
    _old_then_new(world, monkeypatch)
    assert _said(world)[0] == ["#7", "#8", "main"]


def test_a_requested_pull_request_goes_before_one_that_waited_longer_and_the_log_says_who_and_when(world, monkeypatch):
    _old_then_new(world, monkeypatch)
    mg.ask_first(8, by="alice", at=1_800_000_000.0)
    kinds, said = _said(world)
    assert kinds == ["#8", "#7", "main"]
    line = next(s for s in said if s.startswith("next: #8"))
    assert "asked by alice at 2027-01-15T08:00:00+00:00" in line


def test_a_labelled_pull_request_goes_first(world, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-28T08:00:00Z")
    world["pr"](7, {"a7": "1\n"}, world["base"])
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-28T09:00:00Z")
    world["pr"](8, {"a8": "1\n"}, world["base"], labels=[{"name": mg.FIRST_LABEL}])
    kinds, said = _said(world)
    assert kinds == ["#8", "#7", "main"]
    assert any(s.startswith("next: #8") and mg.FIRST_LABEL in s for s in said)


def test_a_request_goes_before_main_that_has_waited_its_time(world, monkeypatch):
    monkeypatch.setattr(mg, "MAIN_WAIT_S", 0.0)
    world["pr"](7, {"a7": "1\n"}, world["base"])
    mg.ask_first(7)
    assert _said(world)[0][0] == "#7"


def test_two_requests_go_in_the_order_they_were_made(world, monkeypatch):
    _old_then_new(world, monkeypatch)
    mg.ask_first(8, at=100.0)
    mg.ask_first(7, at=200.0)
    assert _said(world)[0] == ["#8", "#7", "main"]


def test_a_request_is_dropped_once_the_pull_request_has_its_verdict_or_is_no_longer_open(world):
    world["pr"](7, {"a7": "1\n"}, world["base"])
    mg.ask_first(7)
    mg.ask_first(99)
    _said(world)
    assert mg.firsts() == {}


def test_the_running_pass_reads_a_request_made_while_it_tested_a_tree(world, monkeypatch):
    _old_then_new(world, monkeypatch)
    world["pr"](9, {"a9": "1\n"}, world["base"])
    asked = []

    class Asks(Suite):
        def __call__(self, argv, cwd, env, capture=False):
            if not asked:
                asked.append(mg.ask_first(9))
            return super().__call__(argv, cwd, env, capture)

    rows = mg.run_pass(world["live"], gh=world["hub"], run=Asks(), say=lambda m: None)
    assert _kinds(rows) == ["#7", "#9", "#8", "main"]


def test_the_position_a_waiting_call_is_told_counts_a_request(world, monkeypatch):
    _old_then_new(world, monkeypatch)
    mg.ask_first(8)
    assert mg.position(world["live"], 8, world["hub"])["ahead"] == 0
    assert mg.position(world["live"], 7, world["hub"])["ahead"] == 1


def test_first_asks_by_the_command_and_needs_a_pull_request(world, monkeypatch, capsys):
    world["pr"](7, {"x": "x\n"})
    monkeypatch.setattr(mg, "start", lambda repo: True)
    monkeypatch.setattr(g, "_gh", lambda argv, cwd=None: world["hub"](argv))
    monkeypatch.setattr(mg, "VERDICT_POLL_S", 0.0)
    assert cmd.cmd_merge_gate(_args(world["live"], first=True)) == 1
    assert mg.firsts() == {}
    rc = cmd.cmd_merge_gate(_args(world["live"], pr=7, first=True))
    assert rc == mg.STILL_QUEUED and mg.firsts()["7"]["by"]
    assert "goes first" in capsys.readouterr().out


# --- main is red ---

def _red_main(world, log: str, state="failure"):
    base = world["base"]
    world["hub"].stamp(base, state, world["tree"](base))
    mg.log_path(base).write_text(log, encoding="utf-8")


def test_while_main_is_red_a_pull_request_touching_a_file_its_log_names_goes_first(world, monkeypatch):
    _old_then_new(world, monkeypatch, new_files={"harness/foo.py": "x\n"})
    _red_main(world, "FAILED tests/test_foo.py::test_x\nharness/foo.py:12: AssertionError\n")
    kinds, said = _said(world)
    assert kinds == ["#8", "#7"]
    assert any(s.startswith("next: #8") and "harness/foo.py" in s and "failing log" in s for s in said)


def test_a_red_main_whose_log_names_nothing_a_pull_request_touches_changes_no_order(world, monkeypatch):
    _old_then_new(world, monkeypatch, new_files={"harness/bar.py": "x\n"})
    _red_main(world, "FAILED tests/test_foo.py::test_x\nharness/foo.py:12: AssertionError\n")
    assert _said(world)[0] == ["#7", "#8"]


def test_a_main_that_is_not_red_does_not_promote_a_pull_request_touching_a_file_in_an_old_log(world, monkeypatch):
    _old_then_new(world, monkeypatch, new_files={"harness/foo.py": "x\n"})
    _red_main(world, "harness/foo.py:12: AssertionError\n", state="success")
    assert _said(world)[0] == ["#7", "#8"]


def test_main_waiting_its_time_still_goes_before_pull_requests_that_fix_nothing(world, monkeypatch):
    monkeypatch.setattr(mg, "MAIN_WAIT_S", 0.0)
    _old_then_new(world, monkeypatch)
    assert _said(world)[0][0] == "main"


# --- shortest selection first ---

def _now_stamp(monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_DATE", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


def test_pull_requests_that_wait_alike_go_in_order_of_the_test_files_they_select(world, monkeypatch):
    sizes = {"big": None, "mid": 9, "small": 2}
    monkeypatch.setattr(mg, "selected", lambda repo, files: sizes[files[0]])
    _now_stamp(monkeypatch)
    for n, f in ((7, "big"), (8, "mid"), (9, "small")):
        world["pr"](n, {f: "1\n"}, world["base"])
    kinds, said = _said(world)
    assert kinds == ["#9", "#8", "#7", "main"]
    assert any(s.startswith("next: #9") and "selects 2 test files" in s for s in said)


def test_the_selector_is_asked_about_each_pull_request_head_once_per_pass(world, monkeypatch):
    asked = []
    monkeypatch.setattr(mg, "selected", lambda repo, files: asked.append(files) or 3)
    _now_stamp(monkeypatch)
    for n in (7, 8, 9):
        world["pr"](n, {f"a{n}": "1\n"}, world["base"])
    _said(world)
    assert sorted(asked) == [["a7"], ["a8"], ["a9"]]


def test_a_short_pull_request_goes_before_a_long_one_that_waited_a_little_longer():
    now = 1_000_000.0
    short, long_ = _item(8, now - 100, size=2), _item(7, now - 600, size=None)
    assert mg._order(short, now) < mg._order(long_, now)


def test_a_pull_request_past_the_age_cap_goes_before_shorter_ones_so_none_starves():
    now = 1_000_000.0
    aged = _item(7, now - mg.AGE_CAP_S - 1, size=None)
    assert mg._order(aged, now) < mg._order(_item(8, now - 100, size=1), now)
    assert mg._order(_item(8, now - 100, size=1), now) < mg._order(_item(7, now - mg.AGE_CAP_S + 60, size=None), now)


def test_pull_requests_past_the_age_cap_go_longest_waiting_first():
    now = 1_000_000.0
    older, newer = _item(7, now - mg.AGE_CAP_S - 500, size=40), _item(8, now - mg.AGE_CAP_S - 100, size=1)
    assert mg._order(older, now) < mg._order(newer, now)


def test_a_pull_request_that_selects_the_whole_suite_goes_after_every_scoped_one():
    now = 1_000_000.0
    assert mg._order(_item(8, now - 100, size=500), now) < mg._order(_item(7, now - 200, size=None), now)


def test_a_lone_pull_request_is_not_measured(world, monkeypatch):
    monkeypatch.setattr(mg, "selected", lambda repo, files: pytest.fail("measured a lone pull request"))
    world["pr"](7, {"a7": "1\n"}, world["base"])
    assert _said(world)[0] == ["#7", "main"]


def test_the_precedence_is_asked_then_fixes_main_then_main_due_then_aged_then_short():
    now = 1_000_000.0
    asked = _item(1, now - 10, first=(5.0, "x"))
    fixes = _item(2, now - 10, fixes="harness/foo.py")
    due = {"pr": None, "since": now - mg.MAIN_WAIT_S - 1}
    aged = _item(3, now - mg.AGE_CAP_S - 1, size=None)
    short = _item(4, now - 10, size=1)
    ranked = sorted([short, aged, due, fixes, asked], key=lambda i: mg._order(i, now))
    assert ranked == [asked, fixes, due, aged, short]


# --- the selection a pull request reaches ---

def _selector(monkeypatch, rc=0, chosen=None, raises=None):
    def run(argv, cwd, env, capture=False, log=None):
        if raises:
            raise raises
        if chosen is not None:
            from pathlib import Path
            Path(argv[argv.index("--out") + 1]).write_text("".join(f"{t}\n" for t in chosen), encoding="utf-8")
        return rc, ""
    monkeypatch.setattr(mg, "_run", run)


def test_the_selection_size_is_the_number_of_test_files_the_scope_tool_writes(world, monkeypatch):
    monkeypatch.setattr(mg, "selected", _REAL_SELECTED)
    _selector(monkeypatch, chosen=["tests/test_a.py", "tests/test_b.py"])
    assert mg.selected(".", ["a.py"]) == 2
    assert list(mg.root().glob("selection-*")) == []
    _selector(monkeypatch)
    assert mg.selected(".", ["Makefile"]) is None


def test_a_selector_that_fails_is_not_the_whole_suite_it_is_an_error_the_pass_says(world, monkeypatch):
    monkeypatch.setattr(mg, "selected", _REAL_SELECTED)
    for kw in ({"rc": 2}, {"raises": OSError("no uv")}):
        _selector(monkeypatch, **kw)
        with pytest.raises(mg.GateError):
            mg.selected(".", ["a.py"])
    _selector(monkeypatch, rc=2)
    _now_stamp(monkeypatch)
    world["pr"](7, {"a7": "1\n"}, world["base"])
    world["pr"](8, {"a8": "1\n"}, world["base"])
    kinds, said = _said(world)
    assert kinds == ["#7", "#8", "main"] and any("selection not measured" in s and "ordered as the whole suite" in s for s in said)


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/merge_gate.py:_named:except")
def test_the_files_a_failing_log_names_are_its_tests_and_the_modules_in_its_tracebacks(world):
    head = world["base"]
    mg.log_path(head).write_text('File "/x/harness/foo.py", line 3\nFAILED tests/test_foo.py::t - boom\n', encoding="utf-8")
    assert mg._named({"head": head}) == {"harness/foo.py", "tests/test_foo.py"}


def test_a_red_main_with_no_readable_log_is_said_and_changes_no_order(world, monkeypatch):
    _old_then_new(world, monkeypatch, new_files={"harness/foo.py": "x\n"})
    world["hub"].stamp(world["base"], "failure", world["tree"](world["base"]))
    kinds, said = _said(world)
    assert kinds == ["#7", "#8"] and any("gate log cannot be read" in s for s in said)


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/merge_gate.py:_save_firsts")
def test_a_second_request_replaces_the_first_for_a_pull_request_and_keeps_the_others():
    mg.ask_first(7, by="alice", at=1.0)
    mg.ask_first(8, by="bob", at=2.0)
    mg.ask_first(7, by="carol", at=3.0)
    assert mg.firsts() == {"7": {"by": "carol", "at": 3.0}, "8": {"by": "bob", "at": 2.0}}


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/merge_gate.py:firsts:except")
def test_an_unreadable_record_of_requests_is_said_and_replaced_not_taken_for_none(world, monkeypatch):
    _old_then_new(world, monkeypatch)
    mg._first_path().write_text("{not json", encoding="utf-8")
    kinds, said = _said(world)
    assert kinds == ["#7", "#8", "main"] and any("--first requests is unreadable" in s for s in said)
    assert mg.firsts() == {}
    world["pr"](9, {"a9": "1\n"}, world["base"])
    world["pr"](10, {"a10": "1\n"}, world["base"])
    mg.ask_first(10)
    assert _said(world)[0][0] == "#10"
