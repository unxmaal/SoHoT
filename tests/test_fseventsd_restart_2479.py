"""A root LaunchDaemon restarts a runaway fseventsd after saving evidence; the harness reads its action log into soh serving and the page. #2479."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from test_needs_you_2134 import NOW, gather

from harness import alert_policy, cli, fseventsd, fseventsd_restart as fsr, knobs, needs_you, status_page as sp, status_words as sw
from tests import conftest

MIB, GIB, HOUR = 1024 ** 2, 1024 ** 3, 3600.0
REPO = Path(__file__).resolve().parent.parent
INSTALL = REPO / "scripts" / "fseventsd-restart-install.sh"
T0 = 1_800_000_000.0


class Machine(fsr.Host):
    """A fake machine: a ps that lists one fseventsd, a kill that obeys or not, evidence commands that succeed or fail; nothing real is touched."""

    def __init__(self, rss=int(6.9 * GIB), pid=500, ignores_term=False, ignores_kill=False, respawn_s=1.0, fail=(), owner="alice"):
        super().__init__(None, owner)
        self.t, self.pid, self.rss, self.ignores_term, self.ignores_kill = T0, pid, rss, ignores_term, ignores_kill
        self.respawn_s, self.fail, self.calls, self.owned, self.killed_at, self.next_pid = respawn_s, set(fail), [], [], None, pid + 1000

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def own(self, path):
        self.owned.append(Path(path))

    def _ps(self):
        if self.killed_at is None:
            return f"{self.pid} {self.rss // 1024} /System/Library/CoreServices/fseventsd\n 1 2048 /sbin/launchd\n"
        if self.respawn_s is not None and self.t - self.killed_at >= self.respawn_s:
            return f"{self.next_pid} {12 * MIB // 1024} /System/Library/CoreServices/fseventsd\n"
        return " 1 2048 /sbin/launchd\n"

    def run(self, name, args, timeout):
        self.calls.append((name, list(args)))
        if name == "ps":
            return (1, "ps: denied") if "ps" in self.fail else (0, self._ps())
        if name == "kill":
            sig = args[0]
            if not ((sig == "-TERM" and self.ignores_term) or (sig == "-KILL" and self.ignores_kill)):
                self.killed_at = self.t
            return 0, ""
        if name in self.fail:
            return 1, f"{name}: failed"
        return 0, f"{name} output for {' '.join(args)}\n"

    def names(self):
        return [c[0] for c in self.calls]

    def signals(self):
        return [c[1][0] for c in self.calls if c[0] == "kill"]


def log(root: Path) -> list[dict]:
    file = root / fsr.LOG_NAME
    return [json.loads(ln) for ln in file.read_text(encoding="utf-8").splitlines()] if file.exists() else []


def test_below_the_threshold_it_reads_ps_and_writes_nothing(tmp_path):
    m = Machine(rss=fsr.THRESHOLD_BYTES - 1)
    assert fsr.once(m, tmp_path) == (0, None)
    assert m.names() == ["ps"] and list(tmp_path.iterdir()) == []


def test_no_fseventsd_running_does_nothing_and_a_failing_ps_is_an_error_not_a_quiet_pass(tmp_path, capsys):
    m = Machine()
    m.run = lambda name, args, timeout: (0, " 1 2048 /sbin/launchd\n")
    assert fsr.once(m, tmp_path) == (0, None) and list(tmp_path.iterdir()) == []
    assert fsr.once(Machine(fail={"ps"}), tmp_path) == (fsr.RC_PS, None)
    assert "ps rc 1" in capsys.readouterr().err and list(tmp_path.iterdir()) == []


def test_above_the_threshold_it_saves_evidence_then_terms_and_logs_one_line(tmp_path):
    m = Machine()
    rc, entry = fsr.once(m, tmp_path)
    assert rc == 0 and m.signals() == ["-TERM"]
    assert m.names().index("ls") < m.names().index("sample") < m.names().index("top") < m.names().index("kill")
    assert ("ls", ["-laT", fsr.FSEVENTS_DIR]) in m.calls and ("sample", ["500", "5"]) in m.calls
    assert ("top", ["-l", "1", "-stats", "pid,mem,cmprs", "-pid", "500"]) in m.calls and ("kill", ["-TERM", "500"]) in m.calls
    (got,) = log(tmp_path)
    assert got == entry and got["outcome"] == "restarted" and got["rc"] == 0 and got["signal"] == "TERM"
    assert (got["old_pid"], got["old_bytes"], got["new_pid"], got["new_bytes"], got["at"]) == (500, int(6.9 * GIB) // 1024 * 1024, 1500, 12 * MIB, T0)
    ev = Path(got["evidence_dir"])
    assert ev.parent == tmp_path / fsr.EVIDENCE_DIR and ev.name == "20270115T080000Z-pid500" and got["evidence_ok"] is True
    assert sorted(p.name for p in ev.iterdir()) == ["ls.txt", "sample.txt", "top.txt"]
    assert "ls output for -laT" in (ev / "ls.txt").read_text(encoding="utf-8") and "sample output for 500 5" in (ev / "sample.txt").read_text(encoding="utf-8")


def test_the_evidence_and_the_log_are_handed_to_the_owner(tmp_path):
    m = Machine()
    fsr.once(m, tmp_path)
    ev = tmp_path / fsr.EVIDENCE_DIR / "20270115T080000Z-pid500"
    assert {tmp_path / fsr.EVIDENCE_DIR, ev, ev / "ls.txt", ev / "sample.txt", ev / "top.txt", tmp_path / fsr.LOG_NAME} <= set(m.owned)
    assert stat.S_IMODE((ev / "ls.txt").stat().st_mode) == 0o644


def test_a_pid_that_outlives_term_gets_kill_after_the_wait(tmp_path):
    m = Machine(ignores_term=True)
    rc, entry = fsr.once(m, tmp_path)
    assert rc == 0 and m.signals() == ["-TERM", "-KILL"] and entry["signal"] == "KILL" and entry["outcome"] == "restarted"
    assert m.t - T0 >= fsr.TERM_WAIT_S


def test_a_pid_that_survives_kill_is_a_failed_restart_with_no_new_pid(tmp_path):
    m = Machine(ignores_term=True, ignores_kill=True)
    rc, entry = fsr.once(m, tmp_path)
    assert rc == fsr.RC_SURVIVED and entry["outcome"] == "failed" and entry["new_pid"] is None and entry["signal"] == "KILL"
    assert "still alive" in entry["reason"] and "pid 500" in entry["reason"]
    assert [e["outcome"] for e in log(tmp_path)] == ["failed"]


def test_a_daemon_that_never_comes_back_is_a_failed_restart(tmp_path):
    m = Machine(respawn_s=None)
    rc, entry = fsr.once(m, tmp_path)
    assert rc == fsr.RC_NO_NEW_PID and entry["outcome"] == "failed" and "no new fseventsd" in entry["reason"] and entry["new_pid"] is None
    assert m.t - T0 >= fsr.NEW_PID_WAIT_S


def test_a_slow_respawn_inside_the_wait_still_counts_as_a_restart(tmp_path):
    m = Machine(respawn_s=fsr.NEW_PID_WAIT_S - 5)
    assert fsr.once(m, tmp_path)[1]["outcome"] == "restarted"


@pytest.mark.parametrize("failing", ["sample", "ls", "top"])
def test_evidence_that_could_not_be_saved_refuses_the_restart_and_says_so(tmp_path, failing):
    m = Machine(fail={failing})
    rc, entry = fsr.once(m, tmp_path)
    assert rc == fsr.RC_NO_EVIDENCE and m.signals() == [] and entry["outcome"] == "refused" and entry["evidence_ok"] is False
    assert f"{failing} rc 1" in entry["evidence_errors"][0] and "left running" in entry["reason"] and entry["new_pid"] is None
    assert [e["outcome"] for e in log(tmp_path)] == ["refused"]


def test_the_knob_that_allows_a_restart_without_evidence_restarts_and_still_records_the_failure(tmp_path):
    m = Machine(fail={"sample"})
    rc, entry = fsr.once(m, tmp_path, without_evidence=True)
    assert rc == 0 and m.signals() == ["-TERM"] and entry["outcome"] == "restarted" and entry["evidence_ok"] is False
    assert entry["evidence_errors"] and fsr.RESTART_WITHOUT_EVIDENCE is False


def test_an_evidence_dir_behind_a_symlink_is_refused_not_written_through_as_root(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root = tmp_path / "state"
    root.mkdir()
    (root / fsr.EVIDENCE_DIR).symlink_to(elsewhere)
    m = Machine()
    rc, entry = fsr.once(m, root)
    assert rc == fsr.RC_NO_EVIDENCE and "symlink" in entry["evidence_errors"][0] and list(elsewhere.iterdir()) == [] and m.signals() == []


def test_a_log_behind_a_symlink_is_not_written_through_and_the_action_goes_to_stderr(tmp_path, capsys):
    target = tmp_path / "victim"
    target.write_text("keep\n", encoding="utf-8")
    root = tmp_path / "state"
    root.mkdir()
    (root / fsr.LOG_NAME).symlink_to(target)
    rc, entry = fsr.once(Machine(), root)
    assert rc == fsr.RC_LOG and target.read_text(encoding="utf-8") == "keep\n" and entry["outcome"] == "restarted"
    assert "log cannot be written" in capsys.readouterr().err


def test_an_empty_evidence_output_is_a_failure_not_a_saved_set(tmp_path):
    m = Machine()
    real = m.run
    m.run = lambda name, args, timeout: (0, "") if name == "top" else real(name, args, timeout)
    rc, entry = fsr.once(m, tmp_path)
    assert rc == fsr.RC_NO_EVIDENCE and "no output" in entry["evidence_errors"][0]


def test_only_the_newest_sets_are_kept_and_a_folder_that_is_not_a_set_stays(tmp_path):
    folder = tmp_path / fsr.EVIDENCE_DIR
    for day in range(1, 13):
        (folder / f"202701{day:02d}T000000Z-pid{day}").mkdir(parents=True)
    (folder / "notes").mkdir()
    fsr.once(Machine(), tmp_path, keep=10)
    names = sorted(p.name for p in folder.iterdir())
    assert len(names) == 11 and "notes" in names and "20270115T080000Z-pid500" in names
    assert "20270101T000000Z-pid1" not in names and "20270103T000000Z-pid3" not in names and "20270104T000000Z-pid4" in names


def test_each_action_is_one_line_and_the_log_is_trimmed_to_its_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(fsr, "LOG_KEEP_LINES", 2)
    for i in range(5):
        m = Machine(pid=500 + i)
        m.t = T0 + i * 1000
        fsr.once(m, tmp_path)
        if i == 3:
            assert len(log(tmp_path)) == 4, "one line per action until the bound is passed"
    got = log(tmp_path)
    assert [e["old_pid"] for e in got] == [503, 504], "trimmed to the bound once more than twice the bound had accumulated"
    assert all(isinstance(e["at"], float) for e in got)


def test_the_defaults_are_the_runaway_grade_and_the_knobs_are_registered():
    assert fsr.THRESHOLD_BYTES == fseventsd.RUNAWAY_BYTES == 4 * GIB
    assert (fsr.KEEP_SETS, fsr.RESTART_WITHOUT_EVIDENCE, fsr.TERM_WAIT_S) == (10, False, 10.0)
    assert {"fseventsd_restart_threshold", "fseventsd_restart_interval", "fseventsd_restart_kill_wait", "fseventsd_restart_term_wait",
            "fseventsd_restart_new_pid_wait", "fseventsd_restart_cmd"} <= set(knobs.KNOBS)
    assert "FSEVENTSD_RESTART_INTERVAL_S:-300" in INSTALL.read_text(encoding="utf-8")


def shims(bin_dir: Path, state: Path):
    """Executable stand-ins for ps, kill, ls, sample and top; ps lists a new pid once kill has run."""
    bin_dir.mkdir()
    old = "5000 6000000 /System/Library/CoreServices/fseventsd"
    new = "5001 9000 /System/Library/CoreServices/fseventsd"
    scripts = {"ps": f'#!/bin/sh\nif [ -e "{state}/killed" ]; then echo "{new}"; else echo "{old}"; fi\n',
               "kill": f'#!/bin/sh\necho "$@" >> "{state}/kills"; touch "{state}/killed"\n',
               "ls": '#!/bin/sh\necho "drwx fseventsd listing"\n', "sample": '#!/bin/sh\necho "sample of $1"\n',
               "top": '#!/bin/sh\necho "top of $*"\n'}
    for name, body in scripts.items():
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)


def test_the_installed_pair_of_files_runs_alone_as_a_script_with_no_harness_package(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    for f in ("fseventsd.py", "fseventsd_restart.py"):
        shutil.copy(REPO / "harness" / f, lib / f)
    state = tmp_path / "state"
    state.mkdir()
    shims(tmp_path / "bin", state)
    argv = [sys.executable, "-B", "-E", "-s", "-S", str(lib / "fseventsd_restart.py"), "--dir", str(tmp_path / "serving"), "--bin-dir", str(tmp_path / "bin")]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=conftest.CHILD_RUN_S, cwd=tmp_path, env={})
    assert done.returncode == 0, done.stderr
    (got,) = log(tmp_path / "serving")
    assert got["outcome"] == "restarted" and got["old_pid"] == 5000 and got["new_pid"] == 5001
    assert (state / "kills").read_text(encoding="utf-8").split() == ["-TERM", "5000"]
    assert (Path(got["evidence_dir"]) / "sample.txt").read_text(encoding="utf-8") == "sample of 5000\n"
    assert "restarted pid 5000" in done.stdout
    assert subprocess.run(argv[:-4] + ["--help"], capture_output=True, text=True, cwd=tmp_path, env={}, timeout=conftest.CHILD_RUN_S).returncode == 0


def install(*args, env=None):
    base = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}
    return subprocess.run([shutil.which("bash") or "/bin/bash", str(INSTALL), *args], capture_output=True, text=True, timeout=conftest.CHILD_RUN_S, env={**base, **(env or {})})


def test_the_generated_plist_lints_and_runs_the_root_owned_script_as_root_every_interval(tmp_path):
    got = install("--print-plist", "--user", "alice", "--home", "/srv/h")
    assert got.returncode == 0, got.stderr
    assert "<key>UserName</key>" not in got.stdout and "<string>--owner</string>" in got.stdout and "<string>alice</string>" in got.stdout
    assert "<integer>300</integer>" in got.stdout and "<string>/srv/h/serving</string>" in got.stdout
    assert "/usr/local/libexec/sohot-fseventsd-restart/fseventsd_restart.py" in got.stdout and "<key>RunAtLoad</key><true/>" in got.stdout
    if shutil.which("plutil"):
        f = tmp_path / "restart.plist"
        f.write_text(got.stdout, encoding="utf-8")
        lint = subprocess.run(["plutil", "-lint", str(f)], capture_output=True, text=True)
        assert lint.returncode == 0, lint.stdout + lint.stderr
    else:
        pytest.skip("plutil is absent: the plist was checked as text only")


def test_the_install_knobs_reach_the_plist_and_the_defaults_pass_none():
    quiet = install("--print-plist", "--user", "alice", "--home", "/srv/h").stdout
    assert "--threshold-bytes" not in quiet and "--keep" not in quiet and "--restart-without-evidence" not in quiet
    got = install("--print-plist", "--user", "alice", "--home", "/srv/h",
                  env={"FSEVENTSD_RESTART_INTERVAL_S": "60", "FSEVENTSD_RESTART_THRESHOLD_BYTES": "123", "FSEVENTSD_RESTART_KEEP": "3",
                       "FSEVENTSD_RESTART_WITHOUT_EVIDENCE": "1"}).stdout
    assert "<integer>60</integer>" in got and "<string>--threshold-bytes</string>\n<string>123</string>" in got
    assert "<string>--keep</string>\n<string>3</string>" in got and "<string>--restart-without-evidence</string>" in got


def test_the_installer_says_what_it_will_do_without_root_and_changes_nothing():
    got = install("--dry-run", "--user", "alice", "--home", "/srv/h")
    assert got.returncode == 0 and "this will:" in got.stdout and "owned by root" in got.stdout and "claude-code#98769" in got.stdout
    assert "restarted at once" in got.stdout


@pytest.mark.parametrize("args", [(), ("--refresh",), ("--uninstall",)])
def test_installing_refreshing_and_uninstalling_need_root_and_a_named_user(args):
    got = install(*args, "--user", "alice", "--home", "/srv/h")
    assert got.returncode == 2 and "sudo" in got.stderr
    nobody = install(*args)
    assert nobody.returncode == 2 and "--user" in nobody.stderr


def test_the_installer_has_every_path_an_idempotent_install_needs():
    text = INSTALL.read_text(encoding="utf-8")
    for needle in ("unload()", "--uninstall", "--refresh", "launchctl bootstrap system", "rm -f \"$PLIST\"", "chown root:wheel", "plutil -lint"):
        assert needle in text
    assert text.index("unload\nplist >") < text.rindex("launchctl bootstrap system"), "an installed daemon is unloaded before it is replaced"


def act(outcome="restarted", at=NOW - 600, old=int(6.9 * GIB), **kw):
    row = {"at": at, "old_pid": 500, "old_bytes": old, "evidence_dir": "/ev/20270115T080000Z-pid500", "evidence_ok": True, "new_pid": 1500,
           "new_bytes": 12 * MIB, "outcome": outcome, "reason": "", "rc": 0}
    return {**row, **kw}


def plant_acts(*rows):
    file = fseventsd.restarts_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def plant_readings(*rows):
    for ago, size, pid in rows:
        fseventsd.record({"at": NOW - ago * HOUR, "pid": pid, "rss_bytes": int(size)})


def test_a_restart_line_says_when_from_how_much_and_that_sessions_lose_file_watching():
    text = fseventsd.restart_line([act()], NOW)
    assert "restarted at" in text and "from 6.9 GiB" in text and "pid 500 to 1500" in text and "10 min ago" in text
    assert "/ev/20270115T080000Z-pid500" in text and "claude-code#98769" in text and "lose file watching" in text
    assert fseventsd.restart_line([], NOW) == ""
    assert "restart FAILED" in fseventsd.restart_line([act("failed", reason="pid 500 is still alive")], NOW)
    refused = fseventsd.restart_line([act("refused", evidence_dir=None, reason="evidence not saved")], NOW)
    assert "refused to restart" in refused and "no evidence saved" in refused


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/fseventsd.py:restarts:except")
def test_a_missing_action_log_is_empty_a_stray_line_is_skipped_and_an_all_stray_log_is_an_error(tmp_path):
    assert fseventsd.restarts() == []
    file = tmp_path / "a.jsonl"
    file.write_text("garbled\n" + json.dumps(act()) + "\n" + json.dumps({"at": 1, "outcome": "other", "old_pid": 1, "old_bytes": 1}) + "\n", encoding="utf-8")
    assert [r["outcome"] for r in fseventsd.restarts(file=file)] == ["restarted"]
    assert fseventsd.restarts(NOW, file=file) == []
    file.write_text("garbled\n{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="none is a restart action"):
        fseventsd.restarts(file=file)


def test_a_failed_restart_is_active_until_a_later_reading_is_below_runaway_or_a_later_restart_succeeds():
    failed = act("failed", at=NOW - 3 * HOUR)
    still = [{"at": NOW - HOUR, "pid": 500, "rss_bytes": 7 * GIB}]
    assert fseventsd.restart_failure([failed], still) == failed
    assert fseventsd.restart_failure([failed], [{"at": NOW - HOUR, "pid": 600, "rss_bytes": 20 * MIB}]) is None
    assert fseventsd.restart_failure([failed], [{"at": NOW - 4 * HOUR, "pid": 600, "rss_bytes": 20 * MIB}]) == failed
    assert fseventsd.restart_failure([failed, act(at=NOW - 2 * HOUR)], still) is None
    assert fseventsd.restart_failure([], still) is None and fseventsd.restart_failure([act()], still) is None


def test_a_successful_restart_is_an_info_line_on_the_page_and_no_needs_you_item(tmp_path):
    plant_readings((1, 20 * MIB, 1500))
    plant_acts(act())
    r = gather(tmp_path)
    keys = [c["key"] for c in r["needs_you"]]
    assert "fseventsd-restart-failed" not in keys and "fseventsd-runaway" not in keys
    assert "claude-code#98769" in r["stops"]["fseventsd"]["restart_line"]
    assert any("restarted at" in x and "claude-code#98769" in x for x in sp.lines(r)["Services"])
    assert "restarted at" in sp.page(r, NOW, token="tok")


@pytest.mark.parametrize("outcome, reason", [("failed", "pid 500 is still alive 10 s after KILL"), ("refused", "evidence not saved, so fseventsd was left running: sample rc 1")])
def test_a_failed_or_refused_restart_is_one_owner_item_with_the_reason_and_the_manual_steps(tmp_path, outcome, reason):
    plant_readings((0.5, 7 * GIB, 500), (0.1, 7 * GIB, 500))
    plant_acts(act(outcome, at=NOW - 0.3 * HOUR, reason=reason, new_pid=None, new_bytes=None))
    r = gather(tmp_path)
    (c,) = [c for c in r["needs_you"] if c["key"] == "fseventsd-restart-failed"]
    assert reason in c["why"] and c["since"] == NOW - 0.3 * HOUR and c["source"] == "fseventsd"
    (item,) = [i for i in r["summary"]["owner"] if i["key"] == "fseventsd-restart-failed"]
    assert reason in item["what"] or reason in item["action"] or reason in c["why"]
    assert "sudo kill -TERM 500" in item["action"] and "sudo kill -KILL 500" in item["action"]
    assert "/ev/20270115T080000Z-pid500" in item["action"]
    assert alert_policy.outage("needs-you", needs_you.SERVICE + "fseventsd-restart-failed") == "serving memory"
    assert any("FAILED" in x or "refused" in x for x in sp.lines(r)["Services"])


def test_a_failed_restart_item_clears_when_the_daemon_is_small_again(tmp_path):
    plant_readings((2, 7 * GIB, 500), (0.2, 30 * MIB, 700))
    plant_acts(act("failed", at=NOW - 1 * HOUR))
    assert "fseventsd-restart-failed" not in [c["key"] for c in gather(tmp_path)["needs_you"]]


def test_an_unreadable_action_log_is_said_and_never_hides_the_runaway_item(tmp_path):
    plant_readings((0.5, 5 * GIB, 7), (0.1, 5 * GIB, 7))
    fseventsd.restarts_path().parent.mkdir(parents=True, exist_ok=True)
    fseventsd.restarts_path().write_text("garbled\n", encoding="utf-8")
    r = gather(tmp_path)
    assert "fseventsd-runaway" in [c["key"] for c in r["needs_you"]]
    assert "restart log cannot be read" in r["stops"]["fseventsd"]["restart_line"]


def test_the_runaway_item_tells_the_owner_how_to_install_the_restarter(tmp_path):
    what, why, action = sw._fseventsd({"facts": {"pid": 9, "gib": 5.0}})
    assert "scripts/fseventsd-restart-install.sh" in action and action.index("sudo kill -TERM 9") < action.index("fseventsd-restart-install")
    w, y, a = sw._fseventsd_restart_failed({"facts": {}, "why": ""})
    assert "<pid>" in a and w.endswith(".")


def test_soh_serving_prints_the_restart_line_and_json_carries_the_actions(tmp_path, capsys):
    import time
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert cli.main(["serving", "--rows", str(empty)]) == 0
    assert "restarted at" not in capsys.readouterr().out
    now = time.time()
    plant_acts(act(at=now - 300))
    assert cli.main(["serving", "--rows", str(empty), "--json"]) == 0
    got = capsys.readouterr()
    assert "fseventsd: restarted at" in got.err + got.out and "from 6.9 GiB" in got.err + got.out
    assert json.loads(got.out)["fseventsd"]["restarts"][0]["new_pid"] == 1500
    fseventsd.restarts_path().write_text("garbled\n", encoding="utf-8")
    assert cli.main(["serving", "--rows", str(empty)]) == 0
    assert "the restart log cannot be read" in capsys.readouterr().out
