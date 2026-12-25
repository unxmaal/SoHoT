"""The serving probe on a plain LAN: errno 65 read as Local Network privacy, installed as a LaunchDaemon that proves one call first (#2338)."""
from __future__ import annotations

import errno
import os
import plistlib
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness import serving_probe as sp
from tests import conftest
from tests.test_serving_probe_2320 import fake  # noqa: F401  (the fixture)

REPO = Path(__file__).resolve().parent.parent
INSTALLER = REPO / "scripts" / "serving-probe-install.sh"
LABEL = "com.unxmaal.serving-probe"
NO_ROUTE = OSError(errno.EHOSTUNREACH, "No route to host")


def _script(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def _reasons(url):
    return {r["reason"] for r in sp.run_once(url)}


@pytest.fixture
def no_route_urllib(monkeypatch):
    def refuse(*a, **kw):
        raise urllib.error.URLError(NO_ROUTE)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)


def test_errno_65_to_a_host_that_answers_ping_is_local_network_privacy_not_unreachable(no_route_urllib, monkeypatch):
    monkeypatch.setattr(sp, "answers_ping", lambda host: host == "serving.example")
    got = _reasons("http://serving.example:8899/mcp")
    assert len(got) == 1
    (why,) = got
    assert why.startswith("blocked by macOS Local Network privacy")
    assert "LaunchDaemon" in why and "AllowedEthernetLocalNetworkAddresses" in why and "TN3179" in why
    assert len(why) <= sp.REASON_CHARS and not why.startswith("unreachable")


def test_errno_65_to_a_host_that_does_not_answer_ping_stays_unreachable(no_route_urllib, monkeypatch):
    monkeypatch.setattr(sp, "answers_ping", lambda host: False)
    (why,) = _reasons("http://serving.example:8899/mcp")
    assert why.startswith("unreachable") and "Local Network" not in why


def test_another_errno_to_a_host_that_answers_ping_is_not_called_privacy(monkeypatch):
    monkeypatch.setattr(sp, "answers_ping", lambda host: True)

    def refuse(*a, **kw):
        raise urllib.error.URLError(OSError(errno.ECONNREFUSED, "Connection refused"))
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    (why,) = _reasons("http://serving.example:8899/mcp")
    assert why.startswith("unreachable") and "Local Network" not in why


def test_check_says_reached_for_a_live_url_and_the_reason_for_a_dead_one(fake, capsys):
    assert sp.main(["check", "--url", fake.url]) == 0
    assert capsys.readouterr().out.startswith("reached ")
    assert sp.main(["check", "--url", "http://127.0.0.1:9/mcp"]) == 1
    assert capsys.readouterr().out.startswith("FAIL unreachable")


@pytest.fixture
def installer(tmp_path):
    """Run the installer with fake id, dscl, chown, chmod and launchctl on PATH: no sudo and no launchd."""
    home, bindir, daemons = tmp_path / "home", tmp_path / "bin", tmp_path / "daemons"
    for d in (home, bindir, daemons):
        d.mkdir()
    log, chowns = tmp_path / "launchctl.log", tmp_path / "chown.log"
    _script(bindir / "id", 'case "$#" in 0) echo "${FAKE_UID:-0}" ;; *) [ "$1" = -u ] && [ "$#" = 1 ] && echo "${FAKE_UID:-0}" || echo 501 ;; esac\n')
    _script(bindir / "dscl", f'echo "NFSHomeDirectory: {home}"\n')
    _script(bindir / "chown", f'echo "$@" >> {chowns}\n')
    _script(bindir / "chmod", f'echo "chmod $@" >> {chowns}\n')
    _script(bindir / "launchctl", f'''echo "$@" >> {log}
case "$1" in
  print) case " $LOADED " in *" $2 "*) exit 0 ;; esac; exit 1 ;;
  bootstrap)
    case "$3" in
      *.check.plist) "$PYX" -c 'import plistlib,subprocess,sys;p=plistlib.load(open(sys.argv[1],"rb"));subprocess.run(p["ProgramArguments"],stdout=open(p["StandardOutPath"],"w"),stderr=subprocess.STDOUT)' "$3" ;;
    esac ;;
esac
''')

    def run(*args, sudo_user="alice", uid="0", loaded="", python=None):
        env = {k: v for k, v in os.environ.items() if k != "SUDO_USER"}
        env.update(HOME="/nonexistent-home", PATH=str(bindir) + os.pathsep + env["PATH"], FAKE_UID=uid, LOADED=loaded, PYX=sys.executable,
                   SERVING_PROBE_PYTHON=python or sys.executable, SERVING_PROBE_DAEMON_DIR=str(daemons))
        if sudo_user:
            env["SUDO_USER"] = sudo_user
        got = subprocess.run(["/bin/bash", str(INSTALLER), *args], capture_output=True, text=True, env=env, timeout=conftest.CHILD_RUN_S)
        return got
    run.home, run.daemons, run.log, run.chowns = home, daemons, log, chowns
    return run


def _calls(path):
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_the_installer_writes_a_daemon_that_runs_as_the_invoking_user_after_one_call_got_through(fake, installer):
    got = installer(fake.url)
    assert got.returncode == 0, got.stderr
    assert "reached " in got.stdout and "installed %s as a LaunchDaemon running as alice" % LABEL in got.stdout
    plist = plistlib.loads((installer.daemons / (LABEL + ".plist")).read_bytes())
    mine = str(installer.home / ".serving-probe")
    assert plist["Label"] == LABEL and plist["UserName"] == "alice" and plist["StartInterval"] == 300 and plist["RunAtLoad"] is True
    assert plist["ProgramArguments"][-5:] == ["run", "--url", fake.url, "--rows", mine + "/rows.jsonl"]
    assert plist["StandardOutPath"] == plist["StandardErrorPath"] == mine + "/last.log"
    assert plist["EnvironmentVariables"]["HOME"] == str(installer.home)
    assert [c for c in _calls(installer.log) if c.startswith("bootstrap")] == ["bootstrap system %s" % (installer.daemons / (LABEL + ".check.plist")),
                                                                              "bootstrap system %s" % (installer.daemons / (LABEL + ".plist"))]
    assert not (installer.daemons / (LABEL + ".check.plist")).exists()


def test_the_daemon_plist_is_root_owned_and_every_file_in_the_users_directory_is_the_users(fake, installer):
    assert installer(fake.url).returncode == 0
    calls = _calls(installer.chowns)
    plist = str(installer.daemons / (LABEL + ".plist"))
    assert "root:wheel " + plist in calls and "chmod 0644 " + plist in calls
    mine = str(installer.home / ".serving-probe")
    assert calls.count("-R alice " + mine) == 2
    assert not [c for c in calls if mine in c and c.startswith("root")]
    assert (installer.home / ".serving-probe" / "last.log").exists()


def test_the_installer_boots_out_and_removes_an_old_launchagent_of_the_same_label(fake, installer):
    agents = installer.home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (agents / (LABEL + ".plist")).write_text("old", encoding="utf-8")
    assert installer(fake.url, loaded="gui/501/" + LABEL).returncode == 0
    assert "bootout gui/501/" + LABEL in _calls(installer.log)
    assert not (agents / (LABEL + ".plist")).exists()
    assert not [c for c in _calls(installer.log) if c.startswith("bootstrap gui")]


def test_the_installer_installs_nothing_when_the_call_does_not_get_through(installer):
    got = installer("http://127.0.0.1:9/mcp")
    assert got.returncode == 1 and "not installed" in got.stderr and "FAIL" in got.stderr and "exemption" not in got.stderr
    assert not (installer.daemons / (LABEL + ".plist")).exists()
    assert len([c for c in _calls(installer.log) if c.startswith("bootstrap")]) == 1


def test_an_errno_65_from_the_daemon_is_said_plainly_to_mean_the_exemption_does_not_hold(tmp_path, installer):
    blocked = _script(tmp_path / "py", "echo 'FAIL blocked by macOS Local Network privacy (errno 65, host answers ping)'\n")
    got = installer("http://127.0.0.1:9/mcp", python=blocked)
    assert got.returncode == 1 and "daemon exemption does not hold on this build" in got.stderr and "CIDR" in got.stderr
    assert not (installer.daemons / (LABEL + ".plist")).exists()


@pytest.mark.parametrize("who,uid", [("alice", "501"), ("", "0"), ("root", "0")])
def test_the_installer_refuses_without_sudo_from_a_user_account_and_touches_nothing(installer, who, uid):
    got = installer("http://127.0.0.1:9/mcp", sudo_user=who, uid=uid)
    assert got.returncode == 2 and "run this with sudo" in got.stderr
    assert not list(installer.daemons.iterdir()) and not list(installer.home.iterdir())
    assert not _calls(installer.log) and not _calls(installer.chowns)


def test_uninstall_removes_the_daemon_and_the_old_agent_and_keeps_the_rows(installer):
    mine = installer.home / ".serving-probe"
    mine.mkdir()
    (mine / "rows.jsonl").write_text("{}\n", encoding="utf-8")
    (installer.daemons / (LABEL + ".plist")).write_text("x", encoding="utf-8")
    got = installer("--uninstall", loaded="system/%s gui/501/%s" % (LABEL, LABEL))
    assert got.returncode == 0, got.stderr
    assert not list(installer.daemons.iterdir()) and (mine / "rows.jsonl").exists()
    assert {"bootout system/" + LABEL, "bootout gui/501/" + LABEL} <= set(_calls(installer.log))


def test_uninstall_refuses_without_sudo(installer):
    (installer.daemons / (LABEL + ".plist")).write_text("x", encoding="utf-8")
    got = installer("--uninstall", sudo_user="", uid="501")
    assert got.returncode == 2 and (installer.daemons / (LABEL + ".plist")).exists()
