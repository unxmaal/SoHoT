"""A killed merge gate leaves nothing, and the next pass collects what a harder kill left, proving the owner dead first. #2569."""
from __future__ import annotations

import _thread
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness import exclusive
from harness import merge_gate as mg
from harness import proc_identity
from tests.test_merge_gate_2110 import Suite, _git, _pass, world  # noqa: F401 - the fixture

STOP = 'pid="$(head -1 "$LOCALHARNESS_HOME/test-pg/data/postmaster.pid")"; kill "$pid"; while kill -0 "$pid" 2>/dev/null; do sleep 0.1; done\n'


def _worktrees(world) -> list[str]:
    return [ln[9:] for ln in _git(world["live"], "worktree", "list", "--porcelain").splitlines() if ln.startswith("worktree ")]


@pytest.fixture
def started():
    pids = []
    yield pids
    for pid in pids:
        if proc_identity.alive(pid):
            os.kill(pid, signal.SIGTERM)


def _detached(started) -> int:
    """A process that is no child of this test, as a server a gate started is."""
    out = subprocess.run([shutil.which("sh"), "-c", "sleep 120 >/dev/null 2>&1 & echo $!"], capture_output=True, text=True, check=True).stdout
    started.append(int(out))
    time.sleep(0.2)
    return int(out)


def _dead_owner() -> dict:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    rec = proc_identity.identity(proc.pid)
    proc.kill()
    proc.wait()
    return rec


def _gate(world, started, name="a1b2c3d4e5f6", owner="dead", server="own", stop=STOP):
    """A gate directory a pass left: its worktree, its scratch home with a running 'Postgres', and an owner record."""
    work = mg.root() / name
    work.mkdir()
    _git(world["live"], "worktree", "add", "-q", "--detach", str(work / "tree"), "HEAD")
    (work / "tree" / "scripts").mkdir()
    (work / "tree" / "scripts" / "test-pg.sh").write_text(stop, encoding="utf-8")
    data = work / "home" / "test-pg" / "data"
    data.mkdir(parents=True)
    mg.log_path(name * 3).write_text("kept\n", encoding="utf-8")
    pid = 0
    if server:
        pid = _detached(started)
        epoch = proc_identity.began(pid) + (3600 if server == "reused" else 0)
        home = data if server == "own" or server == "reused" else work.parent.parent / "elsewhere"
        (data / "postmaster.pid").write_text(f"{pid}\n{home}\n{epoch}\n55433\n", encoding="utf-8")
    rec = {"dead": _dead_owner, "live": lambda: proc_identity.identity(os.getpid()),
           "unsure": lambda: {"pid": os.getpid(), "pgid": None, "started": ""}}.get(owner)
    if rec:
        (work / mg.OWNER).write_text(json.dumps(rec()), encoding="utf-8")
    return work, pid


def _collect(world) -> list[str]:
    return mg.collect(world["live"])


def test_a_gate_killed_mid_suite_leaves_no_tree_server_or_worktree_entry(world, monkeypatch):
    world["pr"](7, {"x": "x\n"})
    stopped = []
    real = mg._stop_cluster
    monkeypatch.setattr(mg, "_stop_cluster", lambda work, home, log=None, script=None: (stopped.append(work), real(work, home, log, script)))

    def killed(argv, cwd, env, capture=False):
        os.kill(os.getpid(), signal.SIGTERM)
        raise AssertionError("the pass went on after SIGTERM")

    with pytest.raises(SystemExit) as gone:
        mg.run_pass(world["live"], gh=world["hub"], run=killed, say=lambda m: None, only=7)
    assert gone.value.code == 128 + signal.SIGTERM
    assert len(stopped) == 1 and not stopped[0].exists()
    assert [p for p in mg.root().iterdir() if p.is_dir()] == []
    assert _worktrees(world) == [str(world["live"].resolve())]


def test_a_pass_restores_the_signal_handlers_it_took(world):
    before = signal.getsignal(signal.SIGTERM)
    _pass(world)
    assert signal.getsignal(signal.SIGTERM) == before


def test_a_step_cut_short_takes_what_it_started_with_it(tmp_path):
    mark = tmp_path / "grandchild"
    code = f"import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); open({str(mark)!r}, 'w').write(str(p.pid)); time.sleep(120)"
    threading.Timer(1.5, _thread.interrupt_main).start()
    with pytest.raises(KeyboardInterrupt):
        mg._run([sys.executable, "-c", code], tmp_path, {})
    pid = int(mark.read_text(encoding="utf-8"))
    for _ in range(50):
        if not proc_identity.alive(pid):
            break
        time.sleep(0.1)
    assert proc_identity.alive(pid) is False


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/merge_gate.py:_postmaster:except")
def test_no_server_and_a_pid_file_that_cannot_be_read_are_told_apart(world, started):
    work, pid = _gate(world, started)
    assert mg._postmaster(work) == pid
    (work / "home" / "test-pg" / "data" / "postmaster.pid").write_text("garbage", encoding="utf-8")
    assert mg._postmaster(work) is None
    (work / "home" / "test-pg" / "data" / "postmaster.pid").unlink()
    assert mg._postmaster(work) == 0


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/proc_identity.py:alive:except")
def test_a_pid_that_is_gone_a_pid_that_runs_and_one_that_cannot_be_told_are_three_answers(monkeypatch, started):
    pid = _detached(started)
    assert proc_identity.alive(pid) is True
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if proc_identity.alive(pid) is False:
            break
        time.sleep(0.1)
    assert proc_identity.alive(pid) is False

    def denied(_pid):
        raise PermissionError

    monkeypatch.setattr(proc_identity, "_group", denied)
    assert proc_identity.alive(pid) is None


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/merge_gate.py:tested")
def test_a_directory_an_earlier_pass_left_for_the_same_head_does_not_leak_into_the_next_tree(world, monkeypatch):
    monkeypatch.setattr(mg, "collect", lambda repo: [])
    head = world["pr"](7, {"x": "x\n"})
    old = mg.root() / head[:12] / "home"
    old.mkdir(parents=True)
    (old / "stale").write_text("left by a pass", encoding="utf-8")
    seen = []

    def run(argv, cwd, env, capture=False):
        seen.append((Path(cwd).parent / "home" / "stale").exists())
        return 0, ""

    mg.run_pass(world["live"], gh=world["hub"], run=run, say=lambda m: None, only=7)
    assert seen and not any(seen)


def test_a_dead_owners_directory_server_and_worktree_are_collected_and_its_log_kept(world, started):
    work, pid = _gate(world, started)
    said = _collect(world)
    assert not work.exists() and proc_identity.alive(pid) is False
    assert str(work / "tree") not in "\n".join(_worktrees(world))
    assert mg.log_path("a1b2c3d4e5f6" * 3).read_text(encoding="utf-8") == "kept\n"
    lines = (mg.root() / "pass.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and "a1b2c3d4e5f6" in lines[0] and said == lines


def test_a_directory_with_no_owner_record_is_collected_once_the_lock_is_ours(world, started):
    work, pid = _gate(world, started, owner="none")
    _collect(world)
    assert not work.exists() and proc_identity.alive(pid) is False


def test_a_live_owners_directory_and_server_are_left_alone(world, started):
    work, pid = _gate(world, started, owner="live")
    assert _collect(world) == []
    assert (work / "tree").exists() and proc_identity.alive(pid) is True
    assert str(work / "tree") in "\n".join(_worktrees(world)) or str((work / "tree").resolve()) in "\n".join(_worktrees(world))
    assert not (mg.root() / "pass.log").exists()


def test_an_owner_that_cannot_be_told_is_left_alone(world, started):
    work, pid = _gate(world, started, owner="unsure")
    _collect(world)
    assert work.exists() and proc_identity.alive(pid) is True


def test_an_unreadable_owner_record_is_left_alone(world, started):
    work, pid = _gate(world, started, owner="dead")
    (work / mg.OWNER).write_text("{", encoding="utf-8")
    _collect(world)
    assert work.exists() and proc_identity.alive(pid) is True


def test_a_server_whose_data_directory_is_outside_the_gate_directory_is_not_stopped(world, started):
    work, pid = _gate(world, started, server="elsewhere")
    _collect(world)
    assert not work.exists() and proc_identity.alive(pid) is True


def test_a_pid_that_is_another_process_now_is_not_stopped(world, started):
    work, pid = _gate(world, started, server="reused")
    _collect(world)
    assert not work.exists() and proc_identity.alive(pid) is True


def test_a_server_that_will_not_stop_keeps_its_directory(world, started):
    work, pid = _gate(world, started, stop="true\n")
    _collect(world)
    assert work.exists() and proc_identity.alive(pid) is True


def test_a_locked_worktree_entry_whose_directory_is_gone_is_removed_and_one_elsewhere_is_not(world, tmp_path):
    gone, elsewhere = mg.root() / "0123456789ab" / "tree", tmp_path / "other-tree"
    for path in (gone, elsewhere):
        _git(world["live"], "worktree", "add", "-q", "--detach", "--lock", str(path), "HEAD")
    for path in (gone.parent, elsewhere):
        subprocess.run(["rm", "-rf", str(path)], check=True)
    assert _collect(world)
    listed = "\n".join(_worktrees(world))
    assert "0123456789ab" not in listed and "other-tree" in listed


def test_nothing_collected_writes_nothing(world):
    assert _collect(world) == [] and not (mg.root() / "pass.log").exists()


def test_a_pass_that_does_not_hold_the_lock_collects_nothing(world, started):
    work, _ = _gate(world, started)
    fd = os.open(mg.root() / "lock", os.O_RDWR | os.O_CREAT, 0o644)
    assert exclusive._take(fd)
    try:
        _pass(world)
    finally:
        exclusive._release(fd)
        os.close(fd)
    assert work.exists()


def test_a_pass_that_holds_the_lock_collects_before_it_tests(world, started):
    work, pid = _gate(world, started)
    world["pr"](7, {"x": "x\n"})
    _pass(world, only=7)
    assert not work.exists() and proc_identity.alive(pid) is False


def test_a_pass_records_who_it_is_in_the_directory_it_tests_in(world):
    world["pr"](7, {"x": "x\n"})
    seen = []

    def run(argv, cwd, env, capture=False):
        seen.append(json.loads((Path(cwd).parent / mg.OWNER).read_text(encoding="utf-8")))
        return 0, ""

    mg.run_pass(world["live"], gh=world["hub"], run=run, say=lambda m: None, only=7)
    assert seen and seen[0] == proc_identity.identity(os.getpid())
