"""An external harness over the agent lane: declaration, install, jail, run and pairing against current. #2509 slice 2."""
from __future__ import annotations

import dataclasses
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from evals import harness_jail as jail
from evals import run
from evals.core import load_cases
from evals.runners import external
from evals.runners.agent import AgentRunner
from evals.runners.harness import HarnessRunner
from harness import harnesses, methods, paired, reasons
from harness.loopback import ThreadingHTTPServer
from tests import conftest
from tests.test_agent_lane import CASES, Fake, case

needs_jail = pytest.mark.skipif(not jail.available(), reason="the jail is sandbox-exec, macOS only")
ROW = {"name": "x-agent", "source": "https://example.org/x", "pin": "1.2.3", "lanes": ["agent"], "runner": "external",
       "external": {"package": "x-agent", "entry": "xagent", "resolved_by": "2026-12-19", "format": "mini-swe-agent",
                    "argv": ["{task}", "{api_base}", "{steps}"], "env": {"W": "{work}/cfg"}}}
SERVICE_PORT = "agent-read-service-port"


def declared(**over):
    return harnesses.from_row({**ROW, **over, "external": {**ROW["external"], **over.get("external", {})}})


class Gateway(ThreadingHTTPServer):
    """A non-streaming OpenAI gateway on loopback that answers every request with fixed usage and records the paths."""
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen: list = []

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, body.get("model")))
        out = json.dumps({"choices": [{"message": {"role": "assistant", "content": "ok"}}],
                          "usage": {"prompt_tokens": 100, "completion_tokens": 10}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


@pytest.fixture
def gateway():
    g = Gateway()
    threading.Thread(target=g.serve_forever, daemon=True).start()
    yield g
    g.shutdown()


# --- the declaration ---------------------------------------------------------------------------------------------

def test_mini_swe_agent_is_declared_at_an_exact_pin_for_the_agent_lane():
    got = {d.name: d for d in harnesses.load()}["mini-swe-agent"]
    assert got.runner == "external" and got.lanes == ("agent",) and not got.control
    assert harnesses._VERSION.fullmatch(got.pin) and got.external["package"] == "mini-swe-agent"
    assert got.source.startswith("https://") and got.external["resolved_by"]
    assert got.external["env"]["LITELLM_MODE"] == "PRODUCTION"
    assert methods.runs_in("mini-swe-agent:fake", "agent") and not methods.runs_in("mini-swe-agent:fake", "repo")
    assert not methods.is_control("mini-swe-agent:fake") and methods.is_control("current:fake")


@pytest.mark.parametrize("change", [{"pin": "latest"}, {"pin": "3.x"}, {"pin": ">=3.1"}, {"pin": "~=3.1"}, {"pin": "3.1.0rc1"},
                                    {"pin": ""}, {"source": "in-repo"},
                                    {"external": {"resolved_by": ""}}, {"external": {"resolved_by": "yesterday"}},
                                    {"external": {"package": ""}}, {"external": {"entry": "a b"}},
                                    {"external": {"format": "ghost"}}, {"external": {"argv": []}},
                                    {"external": {"argv": ["{nope}"]}}, {"external": {"env": {"W": "{nope}"}}}])
def test_an_external_harness_that_does_not_reproduce_is_refused(change):
    with pytest.raises(ValueError):
        declared(**change)
    assert declared().pin == "1.2.3"


# --- the install -------------------------------------------------------------------------------------------------

class Installer:
    """A stand-in for subprocess.run that records each sandboxed command and lays out what uv would."""

    def __init__(self, version="1.2.3"):
        self.calls, self.cwds, self.version = [], [], version

    def __call__(self, argv, **kw):
        self.calls.append([str(a) for a in argv])
        self.cwds.append(Path(kw["cwd"]))
        task = Path(kw["cwd"])
        if "install" in argv:
            site = task / "venv" / "lib" / "python3.12" / "site-packages"
            (site / f"x_agent-{self.version}.dist-info").mkdir(parents=True)
            (task / "venv" / "bin").mkdir(parents=True, exist_ok=True)
            (task / "venv" / "bin" / "xagent").write_text("#!/bin/sh\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def can_sandbox(monkeypatch):
    from harness import runtime_trials
    monkeypatch.setattr(runtime_trials, "can_sandbox", lambda platform=None: True)


def test_install_pins_the_exact_release_resolved_as_of_its_date_under_the_sandbox(tmp_path, can_sandbox):
    fake = Installer()
    bin_dir = external.install(declared(), tmp_path, fake)
    assert bin_dir == external.env_dir(declared(), tmp_path) / "venv" / "bin"
    pip = next(c for c in fake.calls if "pip" in c)
    assert "x-agent==1.2.3" in pip and "--exclude-newer" in pip and "2026-12-19T23:59:59Z" in pip
    assert all(c[0].endswith("sandbox-exec") for c in fake.calls)
    before = len(fake.calls)
    assert external.install(declared(), tmp_path, fake) == bin_dir and len(fake.calls) == before


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="evals/runners/external.py:install")
@pytest.mark.parametrize("change", [{"external": {"resolved_by": "2026-12-20"}}, {"external": {"package": "y-agent"}},
                                    {"external": {"entry": "yagent"}}])
def test_an_install_is_reused_only_for_the_declaration_it_was_made_for(tmp_path, can_sandbox, change):
    fake = Installer()
    external.install(declared(), tmp_path, fake)
    assert external.installed(declared(), tmp_path) is not None
    assert external.installed(declared(**change), tmp_path) is None
    assert external.installed(declared(pin="1.2.4"), tmp_path) is None


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="evals/runners/external.py:installed:except")
def test_a_missing_or_unreadable_mark_is_not_an_install(tmp_path, can_sandbox):
    assert external.installed(declared(), tmp_path) is None
    external.install(declared(), tmp_path, Installer())
    (external.env_dir(declared(), tmp_path) / external.MARK).write_text("{not json", encoding="utf-8")
    assert external.installed(declared(), tmp_path) is None
    fake = Installer()
    external.install(declared(), tmp_path, fake)
    assert any("install" in c for c in fake.calls) and external.installed(declared(), tmp_path) is not None


@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="evals/runners/external.py:External.execute:install")
@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="evals/runners/external.py:External.prepare:install")
def test_a_scratch_homes_run_installs_into_that_home_and_touches_nothing_of_the_live_one(tmp_path, can_sandbox):
    from harness import paths
    fake = Installer()
    with paths.seated(tmp_path / "scratch"):
        external.External(declared(), run=fake).prepare()
    assert fake.cwds and all((tmp_path / "scratch") in [c, *c.parents] for c in fake.cwds)
    assert not any(paths.DEFAULT_HOME in [c, *c.parents] for c in fake.cwds)
    assert (tmp_path / "scratch" / external.ENVS_DIR).is_dir()


def test_an_install_that_holds_another_version_is_refused(tmp_path, can_sandbox):
    with pytest.raises(external.RunnerError, match="not 1.2.3"):
        external.install(declared(), tmp_path, Installer(version="1.2.4"))
    assert external.installed(declared(), tmp_path) is None


def test_a_host_without_the_sandbox_installs_nothing(tmp_path, monkeypatch):
    from harness import runtime_trials
    monkeypatch.setattr(runtime_trials, "can_sandbox", lambda platform=None: False)
    fake = Installer()
    with pytest.raises(external.RunnerError, match="sandbox-exec"):
        external.install(declared(), tmp_path, fake)
    assert fake.calls == []


# --- the jail ----------------------------------------------------------------------------------------------------

def test_the_profile_opens_one_loopback_port_and_hides_what_it_is_told():
    text = jail.profile(4321, readable=["/nowhere/secret/ok"])
    assert text.count("(allow network") == 1 and '(remote ip "localhost:4321")' in text
    assert "(deny network*)" in text and '(subpath "/nowhere/secret/ok")' in text and '(param "REPO")' in text
    assert text.index("(deny file-read-data)") < text.index('(subpath "/nowhere/secret/ok")')


@pytest.mark.parametrize("url, ok", [("http://127.0.0.1:8080", 8080), ("http://localhost:9", 9), ("127.0.0.1:7", 7),
                                     ("http://gateway.example.org:8080", None), ("http://example.org", None), ("http://127.0.0.1.evil.org:1", None)])
def test_only_a_gateway_on_loopback_is_reachable(url, ok):
    if ok is None:
        with pytest.raises(jail.JailError):
            jail.loopback_port(url)
    else:
        assert jail.loopback_port(url) == ok


def test_a_host_without_the_jail_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(jail.JailError):
        jail.run([sys.executable, "-c", "open('ran','w')"], work=tmp_path / "w", repo_dir=tmp_path, port=1, env={}, timeout=5)
    assert not (tmp_path / "ran").exists()


PROBE = textwrap.dedent("""
    import json, socket, sys
    port, outside, inside = int(sys.argv[1]), sys.argv[2], sys.argv[3]
    got = {}
    def attempt(name, fn):
        try:
            fn()
            got[name] = "allowed"
        except OSError as exc:
            got[name] = "refused"
    def tcp(p):
        s = socket.create_connection(("127.0.0.1", p), timeout=3)
        s.close()
    attempt("gateway", lambda: tcp(port))
    attempt("other_port", lambda: tcp(int(sys.argv[4])))
    attempt("write_outside", lambda: open(outside, "w").write("x"))
    attempt("write_inside", lambda: open(inside, "w").write("x"))
    print(json.dumps(got))
""")


@needs_jail
def test_the_jail_reaches_the_gateway_and_nothing_else_and_writes_only_in_its_dirs(tmp_path, gateway):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        work, repo_dir = tmp_path / "work", tmp_path / "repo"
        repo_dir.mkdir()
        outside = tmp_path / "outside.txt"
        env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work)}
        rc, tail, late = jail.run([sys.executable, "-c", PROBE, str(gateway.server_address[1]), str(outside),
                                   str(repo_dir / "in.txt"), str(other.getsockname()[1])],
                                  work=work, repo_dir=repo_dir, port=gateway.server_address[1], env=env, timeout=60)
    got = json.loads(tail.strip().splitlines()[-1])
    assert (rc, late) == (0, False)
    assert got == {"gateway": "allowed", "other_port": "refused", "write_outside": "refused", "write_inside": "allowed"}
    assert not outside.exists() and (repo_dir / "in.txt").is_file()


READ_PROBE = textwrap.dedent("""
    import json, sys
    got = {}
    for name, path in (p.split("=", 1) for p in sys.argv[1:]):
        try:
            open(path).read()
            got[name] = "read"
        except OSError:
            got[name] = "refused"
    print(json.dumps(got))
""")


@needs_jail
def test_a_harness_reads_only_its_allow_list(tmp_path, gateway):
    home = tmp_path / "home"
    paths = {"store": home / "localharness" / "discovery.db", "install_env": home / "localharness" / "install.env",
             "other_repo": home / "projects" / "other" / "secret.txt", "ssh": home / ".ssh" / "id_ed25519",
             "own_env": tmp_path / "env" / "venv" / "marker.txt"}
    work, repo_dir = tmp_path / "work", tmp_path / "repo"
    paths["case_copy"], paths["run_dir"] = repo_dir / "case.txt", work / "note.txt"
    for p in paths.values():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("s3cret", encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work)}
    rc, tail, _ = jail.run([sys.executable, "-c", READ_PROBE, *(f"{k}={v}" for k, v in paths.items()), "system=/etc/hosts"],
                           work=work, repo_dir=repo_dir, port=gateway.server_address[1], env=env, timeout=60,
                           readable=[tmp_path / "env" / "venv"])
    got = json.loads(tail.strip().splitlines()[-1])
    assert rc == 0 and "s3cret" not in tail
    assert got == {"store": "refused", "install_env": "refused", "other_repo": "refused", "ssh": "refused", "own_env": "read",
                   "case_copy": "read", "run_dir": "read", "system": "read"}


OWNER = textwrap.dedent("""
    import sys
    from pathlib import Path
    from evals import harness_jail as jail
    work, repo_dir = Path(sys.argv[1]), Path(sys.argv[2])
    code = "import os, time; open('child.pid', 'w').write(str(os.getpid())); time.sleep(300)"
    jail.run([sys.executable, "-c", code], work=work, repo_dir=repo_dir, port=1,
             env={"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work)}, timeout=300)
""")


def _until(check, bound=20.0):
    end = time.monotonic() + bound
    while time.monotonic() < end:
        if (got := check()):
            return got
        time.sleep(0.1)
    return None


def _pid_of(path):
    try:
        return int(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@needs_jail
@pytest.mark.gauntlet("a-child-that-outlives-its-owner", site="evals/harness_jail.py:run")
def test_a_harness_dies_with_its_owner_when_the_owner_is_killed(tmp_path):
    work, repo_dir = tmp_path / "work", tmp_path / "repo"
    repo_dir.mkdir()
    owner = subprocess.Popen([sys.executable, "-c", OWNER, str(work), str(repo_dir)], cwd=Path(__file__).resolve().parents[1],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    child = None
    try:
        child = _until(lambda: _pid_of(repo_dir / "child.pid"))
        assert child and _alive(child)
        owner.kill()
        owner.wait(timeout=conftest.CHILD_RUN_S)
        assert _until(lambda: not _alive(child), bound=15) is True, "the jailed harness outlived its killed owner"
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=conftest.CHILD_RUN_S)
        if child and _alive(child):
            os.kill(child, getattr(signal, "SIGKILL", signal.SIGTERM))


@needs_jail
@pytest.mark.gauntlet("a-child-that-outlives-its-owner", site="evals/harness_jail.py:run")
def test_a_harness_past_its_time_is_killed_with_its_children(tmp_path, gateway):
    work, repo_dir = tmp_path / "work", tmp_path / "repo"
    repo_dir.mkdir()
    code = "import subprocess,time; subprocess.Popen(['/bin/sleep','300']); time.sleep(300)"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work)}
    rc, _, late = jail.run([sys.executable, "-c", code], work=work, repo_dir=repo_dir, port=gateway.server_address[1],
                           env=env, timeout=2)
    assert late and rc == -9
    assert subprocess.run(["pgrep", "-f", "sleep 300"], capture_output=True).returncode == 1


# --- a run, graded by the lane -----------------------------------------------------------------------------------

FAKE_AGENT = textwrap.dedent("""\
    #!{python}
    import json, re, sys, time, urllib.request
    task, base, steps = sys.argv[1:4]
    if "::crash::" in task:
        sys.exit(3)
    if "::hang::" in task:
        time.sleep(60)
    req = urllib.request.Request(base + "/chat/completions", json.dumps({{"model": "m", "messages": []}}).encode(),
                                 {{"Content-Type": "application/json"}})
    usage = json.load(urllib.request.urlopen(req, timeout=10))["usage"]
    found = re.search(r"port = (\\d+)", open("config/production.ini").read()) if "port" in task else None
    answer = found.group(1) if found else ""
    open("planted.txt", "w").write("x")
    json.dump({{"info": {{"exit_status": "Submitted", "submission": answer}},
               "messages": [{{"role": "assistant", "extra": {{"actions": [{{"command": "cat"}}], "response": {{"usage": usage}}}}}},
                            {{"role": "tool", "extra": {{"returncode": 0}}}}]}}, open(sys.argv[4], "w"))
""")


@pytest.fixture
def home(tmp_path):
    """A home holding a pre-installed fake harness, so a run installs nothing."""
    d = declared(external={"argv": ["{task}", "{api_base}", "{steps}", "{trajectory}"], "env": {}})
    root = external.env_dir(d, tmp_path)
    bin_dir = root / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    script = bin_dir / "xagent"
    (bin_dir / "python").symlink_to(os.path.realpath(sys.executable))
    script.write_text(FAKE_AGENT.format(python=bin_dir / "python"), encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    (root / external.MARK).write_text(json.dumps(external.mark_of(d)), encoding="utf-8")
    return tmp_path, d


def exec_case(home_dir, d, c, lane, run_dir=None):
    return external.External(d, home=home_dir).execute(c, lane, run_dir)


@needs_jail
def test_an_external_harness_run_is_graded_by_the_lanes_grader_and_carries_its_cost(home, gateway, tmp_path):
    home_dir, d = home
    lane = AgentRunner(gateway.url, "fake")
    out = exec_case(home_dir, d, case(SERVICE_PORT), lane, tmp_path / "runs")
    assert out.result.passed and out.result.failure_class == ""
    assert (out.cost.local_tokens, out.cost.cloud_tokens, out.cost.tool_calls) == (110, 0, 1)
    assert ("/v1/chat/completions", "m") in gateway.seen
    assert (tmp_path / "runs" / "harness" / SERVICE_PORT / "harness.log").is_file()
    lane.cloud = True
    assert exec_case(home_dir, d, case(SERVICE_PORT), lane).cost.cloud_tokens == 110


@needs_jail
def test_the_harness_edits_only_the_cases_own_copy(home, gateway):
    home_dir, d = home
    c = case(SERVICE_PORT)
    exec_case(home_dir, d, c, AgentRunner(gateway.url, "fake"))
    assert not list((Path(c.source).parent / str(c.params["repo"])).rglob("planted.txt"))


@needs_jail
@pytest.mark.parametrize("prompt, cls", [("::crash::", reasons.HARNESS_ERROR), ("::hang::", reasons.TIMEOUT)])
def test_a_harness_that_dies_or_hangs_fails_its_row_with_the_cause(home, gateway, prompt, cls):
    home_dir, d = home
    c = dataclasses.replace(case(SERVICE_PORT), prompt=prompt, params={**case(SERVICE_PORT).params, "timeout_s": 3})
    row = exec_case(home_dir, d, c, AgentRunner(gateway.url, "fake")).result
    assert not row.passed and row.failure_class == cls


def test_a_gateway_off_loopback_is_never_reached(home, tmp_path):
    home_dir, d = home
    row = exec_case(home_dir, d, case(SERVICE_PORT), AgentRunner("http://gateway.example.org:9", "fake")).result
    assert not row.passed and row.failure_class == reasons.HARNESS_ERROR and "loopback" in row.detail


# --- against current ---------------------------------------------------------------------------------------------

@needs_jail
def test_an_external_harness_pairs_against_current_through_the_same_verdict_machinery(home, gateway):
    home_dir, d = home
    cases = [case(SERVICE_PORT)] + [c for c in load_cases(CASES) if c.id != SERVICE_PORT][:6]

    def current(c):
        s = Fake([])
        threading.Thread(target=s.serve_forever, daemon=True).start()
        try:
            return HarnessRunner(AgentRunner(s.url, "fake"), harnesses.of("current:fake"), harnesses.Identity()).run(c)
        finally:
            s.shutdown()

    def external_run(c):
        return HarnessRunner(AgentRunner(gateway.url, "fake"), d, external.External(d, home=home_dir)).run(c)

    def rows(one):
        return [dataclasses.asdict(one(c)) for c in cases]

    cur, ext = rows(current), rows(external_run)
    assert [r["passed"] for r in cur] == [False] * 7 and ext[0]["passed"] and not any(r["passed"] for r in ext[1:])
    cell = paired.pair(cur, ext)
    assert (cell.gained, cell.lost, cell.discordant) == (1, 0, 1) and cell.verdict != "identical"


def test_build_runner_builds_the_external_harness_over_the_lanes_runner_and_warms_by_installing(monkeypatch):
    r = run.build_runner("mini-swe-agent:fake", "http://127.0.0.1:9", None, modality="agent")
    assert isinstance(r, HarnessRunner) and isinstance(r.implementation, external.External) and r.candidate == "mini-swe-agent/fake"
    seen = []
    monkeypatch.setattr(external, "install", lambda declared, home=None, run=None: seen.append(declared.name))
    monkeypatch.setattr(AgentRunner, "warm", lambda self: None)
    r.warm()
    assert seen == ["mini-swe-agent"]
