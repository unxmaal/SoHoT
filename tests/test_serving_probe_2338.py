"""The serving probe on a plain LAN: HTTP through /usr/bin/curl, errno 65 read as Local Network privacy, an installer that proves one call first (#2338)."""
from __future__ import annotations

import errno
import os
import stat
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from harness import serving_probe as sp
from tests.test_serving_probe_2320 import fake  # noqa: F401  (the fixture)

REPO = Path(__file__).resolve().parent.parent
INSTALLER = REPO / "scripts" / "serving-probe-install.sh"
NO_ROUTE = OSError(errno.EHOSTUNREACH, "No route to host")


def _script(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def _reasons(url):
    return {r["reason"] for r in sp.run_once(url)}


@pytest.fixture
def no_route_urllib(monkeypatch):
    monkeypatch.setattr(sp, "CURL", "/nonexistent/curl")

    def refuse(*a, **kw):
        raise urllib.error.URLError(NO_ROUTE)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)


def test_errno_65_to_a_host_that_answers_ping_is_local_network_privacy_not_unreachable(no_route_urllib, monkeypatch):
    monkeypatch.setattr(sp, "answers_ping", lambda host: host == "serving.example")
    got = _reasons("http://serving.example:8899/mcp")
    assert len(got) == 1
    (why,) = got
    assert why.startswith("blocked by macOS Local Network privacy") and "System Settings" in why and "/usr/bin/curl" in why
    assert not why.startswith("unreachable")


def test_errno_65_to_a_host_that_does_not_answer_ping_stays_unreachable(no_route_urllib, monkeypatch):
    monkeypatch.setattr(sp, "answers_ping", lambda host: False)
    (why,) = _reasons("http://serving.example:8899/mcp")
    assert why.startswith("unreachable") and "Local Network" not in why


def test_another_errno_to_a_host_that_answers_ping_is_not_called_privacy(monkeypatch):
    monkeypatch.setattr(sp, "CURL", "/nonexistent/curl")
    monkeypatch.setattr(sp, "answers_ping", lambda host: True)

    def refuse(*a, **kw):
        raise urllib.error.URLError(OSError(errno.ECONNREFUSED, "Connection refused"))
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    (why,) = _reasons("http://serving.example:8899/mcp")
    assert why.startswith("unreachable") and "Local Network" not in why


def test_errno_65_seen_through_curl_is_diagnosed_the_same(tmp_path, monkeypatch):
    fake_curl = _script(tmp_path / "curl", "echo '* connect to 192.0.2.1 port 8899 failed: No route to host' >&2\necho 'curl: (7) Failed to connect' >&2\nexit 7\n")
    monkeypatch.setattr(sp, "CURL", fake_curl)
    monkeypatch.setattr(sp, "answers_ping", lambda host: True)
    (why,) = _reasons("http://serving.example:8899/mcp")
    assert why.startswith("blocked by macOS Local Network privacy")


def test_a_curl_timeout_is_a_timeout_and_a_refusal_is_unreachable(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "CURL", _script(tmp_path / "slow", "echo 'curl: (28) Operation timed out' >&2\nexit 28\n"))
    assert _reasons("http://127.0.0.1:9/mcp") == {"timeout"}
    monkeypatch.setattr(sp, "CURL", _script(tmp_path / "refused", "echo 'curl: (7) Failed to connect to 127.0.0.1 port 9: Couldn'\"'\"'t connect to server' >&2\nexit 7\n"))
    (why,) = _reasons("http://127.0.0.1:9/mcp")
    assert why.startswith("unreachable") and "Couldn't connect" in why


def test_the_probe_makes_its_http_calls_through_curl_to_the_one_url_and_passes(fake, monkeypatch):
    seen = []
    real = subprocess.run

    def spy(cmd, *a, **kw):
        seen.append(cmd)
        return real(cmd, *a, **kw)
    monkeypatch.setattr(subprocess, "run", spy)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: pytest.fail("the probe must not open a socket from python"))
    assert all(r["ok"] for r in sp.run_once(fake.url) if r["lane"] != "repo")
    curls = [c for c in seen if c[0] == sp.CURL]
    assert curls and all(c[-1] == fake.url and "POST" in c for c in curls)


def test_a_server_error_through_curl_is_a_failure_with_its_status(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "CURL", _script(tmp_path / "curl", "cat >/dev/null\nprintf 'HTTP/1.1 500 Internal Server Error\\r\\nContent-Length: 0\\r\\n\\r\\n'\n"))
    (why,) = _reasons("http://127.0.0.1:9/mcp")
    assert "500" in why


def test_check_says_reached_for_a_live_url_and_the_reason_for_a_dead_one(fake, capsys):
    assert sp.main(["check", "--url", fake.url]) == 0
    assert capsys.readouterr().out.startswith("reached ")
    assert sp.main(["check", "--url", "http://127.0.0.1:9/mcp"]) == 1
    assert capsys.readouterr().out.startswith("FAIL unreachable")


@pytest.fixture
def installer(tmp_path):
    """Run the installer against a fake launchctl that runs a bootstrapped job's program at once."""
    home, bindir = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    bindir.mkdir()
    log = tmp_path / "launchctl.log"
    _script(bindir / "launchctl", f'''echo "$@" >> {log}
case "$1" in
  print) exit 1 ;;
  bootstrap)
    case "$3" in
      *.check.plist) "$PYX" -c 'import plistlib,subprocess,sys;a=plistlib.load(open(sys.argv[1],"rb"))["ProgramArguments"];subprocess.run(a,stdout=open(sys.argv[2],"w"),stderr=subprocess.STDOUT)' "$3" "$HOME/.serving-probe/check.log" ;;
    esac ;;
esac
''')
    _script(bindir / "id", "echo 501\n")

    def run(url):
        env = dict(os.environ, HOME=str(home), PATH=str(bindir) + os.pathsep + os.environ["PATH"],
                   SERVING_PROBE_PYTHON=sys.executable, PYX=sys.executable)
        got = subprocess.run(["/bin/bash", str(INSTALLER), url], capture_output=True, text=True, env=env, timeout=120)
        return got, home, log
    return run


def test_the_installer_reports_success_only_after_one_call_reaches_the_url(fake, installer):
    got, home, log = installer(fake.url)
    assert got.returncode == 0, got.stderr
    assert "reached " in got.stdout and "installed com.unxmaal.serving-probe" in got.stdout
    plist = (home / "Library/LaunchAgents/com.unxmaal.serving-probe.plist").read_text(encoding="utf-8")
    assert fake.url in plist and "<string>run</string>" in plist
    assert log.read_text(encoding="utf-8").count("bootstrap") == 2


def test_the_installer_installs_nothing_when_the_call_does_not_get_through(installer):
    got, home, log = installer("http://127.0.0.1:9/mcp")
    assert got.returncode != 0 and "not installed" in got.stderr and "FAIL" in got.stderr
    assert not (home / "Library/LaunchAgents/com.unxmaal.serving-probe.plist").exists()
    assert log.read_text(encoding="utf-8").count("bootstrap") == 1
