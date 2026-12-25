"""The documented split install, audit and rollback steps work whether the serving home's deploy is a link or a checkout, and a hand install on a link checks nothing out. #2553."""
from __future__ import annotations

import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

import shells
from tests import conftest

REPO = Path(__file__).resolve().parents[1]
GEN = REPO / "scripts" / "launchd.sh"
pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS-only")
STUB_GUARD = "import sys\nopen(sys.argv[0].rsplit('/', 2)[0] + '/calls.log', 'a').write('%s %s\\n' % (sys.argv[0].rsplit('/', 1)[1], ' '.join(sys.argv[1:2])))\n"
STUB_RC = "import os, sys\nsys.exit(int(open(os.path.join(os.path.dirname(__file__), '..', 'rc-' + os.path.basename(__file__))).read().strip() or 0))\n"


def _g(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def _launchctl() -> str:
    from tests.test_launchd import FAKE_LAUNCHCTL_794
    return FAKE_LAUNCHCTL_794


class World:
    """An origin with two commits (the second not yet fetched), a release worktree on the first, and the serving home's deploy as a link to it or as a worktree of its own."""

    def __init__(self, tmp_path: Path, kind: str):
        self.tmp, self.kind = tmp_path, kind
        origin, work, self.src = tmp_path / "origin.git", tmp_path / "work", tmp_path / "src"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
        for k, v in (("user.email", "t@example.invalid"), ("user.name", "t")):
            _g(work, "config", k, v)
        (work / "scripts").mkdir()
        for n in ("lan-probe.sh", "serve-audit.sh"):
            (work / "scripts" / n).write_text("exit 0\n", encoding="utf-8")
        self.first = self._commit(work, "one")
        subprocess.run(["git", "clone", "-q", str(origin), str(self.src)], check=True)
        self.second = self._commit(work, "two")
        self.ev, self.sv = tmp_path / "ev", tmp_path / "ev-serving"
        self.rel = self.ev / "releases" / f"5-{self.first[:12]}"
        self.rel.parent.mkdir(parents=True)
        _g(self.src, "worktree", "add", "-q", "--detach", str(self.rel), self.first)
        (self.ev / "deploy").symlink_to(self.rel)
        self.sv.mkdir()
        (self.sv / "role").write_text("serving\n", encoding="utf-8")
        if kind == "link":
            (self.sv / "deploy").symlink_to(self.rel)
        else:
            _g(self.src, "worktree", "add", "-q", "--detach", str(self.sv / "deploy"), self.first)
        self.state, self.root, self.bin, self.hf = tmp_path / "state", tmp_path / "root", tmp_path / "bin", tmp_path / "hf"
        for d in (self.state, self.root / "scripts", self.root / "harness", self.bin, self.hf):
            d.mkdir(parents=True)
        (self.state / "log").write_text("", encoding="utf-8")
        text = GEN.read_text(encoding="utf-8")
        (self.root / "scripts" / "lib.sh").write_text(text[:text.index('case "${1:-}" in')], encoding="utf-8")
        (self.root / "scripts" / "env.sh").write_text((REPO / "scripts" / "env.sh").read_text(encoding="utf-8"), encoding="utf-8")
        for name in ("sweep_guard.py", "deploy_guard.py"):
            (self.root / "harness" / name).write_text(STUB_GUARD + STUB_RC, encoding="utf-8")
            (self.root / f"rc-{name}").write_text("0", encoding="utf-8")
        (self.bin / "launchctl").write_text(_launchctl(), encoding="utf-8")
        (self.bin / "uv").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        for p in self.bin.iterdir():
            p.chmod(0o755)

    @staticmethod
    def _commit(work: Path, msg: str) -> str:
        (work / "f").write_text(msg, encoding="utf-8")
        _g(work, "add", "-A")
        _g(work, "commit", "-q", "-m", msg)
        _g(work, "push", "-q", "origin", "main")
        return _g(work, "rev-parse", "HEAD")

    def calls(self) -> list[str]:
        p = self.root / "calls.log"
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []

    def refuse(self, guard: str) -> None:
        (self.root / f"rc-{guard}").write_text("1", encoding="utf-8")

    def run(self, body: str, *, serving: bool, split: str = "", stub_deploy: bool = False, mode: str = "install"):
        home, deploy = (self.sv, self.sv / "deploy") if serving else (self.ev, self.ev / "deploy")
        stubs = "_run_deployed() { :; }\npreflight() { :; }\n" + ("deploy() { :; }\n" if stub_deploy else "")
        (self.root / "scripts" / "run.sh").write_text(f'source "$(dirname "$0")/lib.sh" {mode}\n{stubs}{body}\n', encoding="utf-8")
        env = {"HOME": str(self.tmp / "home"), "PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin", "LOCALHARNESS_HOME": str(home),
               "LH_DEPLOY": str(deploy), "LH_REPO": str(self.src), "FAKE_STATE": str(self.state), "HF_HOME": str(self.hf),
               "LH_DEFER_WAIT_S": "0", "LH_AUDIT_SETTLE_S": "0", "LH_ROLE": "serving" if serving else "scheduler"}
        if serving:
            env["LH_EVAL_HOME"] = str(self.ev)
        if split:
            env["LH_EVAL_SPLIT"] = split
        return subprocess.run([shells.BASH, str(self.root / "scripts" / "run.sh")], env=env, capture_output=True, text=True, timeout=conftest.CHILD_RUN_S)

    def units(self, prefix: str) -> dict[str, dict]:
        agents = self.tmp / "home" / "Library" / "LaunchAgents"
        return {p.stem.removeprefix(prefix + "."): plistlib.loads(p.read_bytes()) for p in agents.glob(f"{prefix}.*.plist")}


@pytest.fixture(params=["link", "checkout"])
def world(request, tmp_path):
    return World(tmp_path, request.param)


def test_a_hand_install_on_a_serving_link_checks_nothing_out_and_asks_no_gate_but_keeps_the_loop_refusal(tmp_path):
    w = World(tmp_path, "link")
    got = w.run("deploy", serving=True)
    assert got.returncode == 0, got.stderr
    assert "is a link" in got.stdout and _g(w.rel, "rev-parse", "HEAD") == w.first and _g(w.src, "rev-parse", "origin/main") == w.first
    assert w.calls() == ["sweep_guard.py " + str(w.sv)]
    assert (w.sv / "deploy").is_symlink() and (w.ev / "deploy").resolve() == w.rel.resolve()
    w.refuse("sweep_guard.py")
    assert w.run("deploy", serving=True).returncode == 1


def test_a_hand_install_on_a_serving_checkout_still_fetches_gates_and_checks_out(tmp_path):
    w = World(tmp_path, "checkout")
    w.refuse("deploy_guard.py")
    got = w.run("deploy", serving=True)
    assert got.returncode == 1 and _g(w.sv / "deploy", "rev-parse", "HEAD") == w.first
    assert [c.split()[0] for c in w.calls()] == ["sweep_guard.py", "deploy_guard.py"]
    (w.root / "rc-deploy_guard.py").write_text("0", encoding="utf-8")
    assert w.run("deploy", serving=True).returncode == 0 and _g(w.sv / "deploy", "rev-parse", "HEAD") == w.second


def test_the_eval_homes_own_install_is_unchanged_by_the_serving_guard(tmp_path):
    w = World(tmp_path, "link")
    got = w.run("deploy", serving=False)
    assert got.returncode == 0, got.stderr
    assert [c.split()[0] for c in w.calls()] == ["sweep_guard.py", "deploy_guard.py"]
    assert _g(w.src, "rev-parse", "origin/main") == w.second and _g(w.rel, "rev-parse", "HEAD") == w.second


def test_the_documented_split_install_audit_and_rollback_steps_work_on_both_layouts(world):
    ev_prefix, sv_prefix = "com.unxmaal.localharness", "com.unxmaal.localharness-serving"
    one = world.run("install_units", serving=False, split="1", stub_deploy=True)
    assert one.returncode == 0, one.stderr
    assert world.units(ev_prefix)["watchdog"]["EnvironmentVariables"].get("LH_EVAL_SPLIT") == "1"
    two = world.run("deploy\ninstall_units", serving=True)
    assert two.returncode == 0, two.stderr
    sv = world.units(sv_prefix)
    assert {"gateway", "interactive", "mcp", "tts", "watchdog"} <= set(sv)
    for name, unit in sv.items():
        assert unit["WorkingDirectory"] == str(world.sv / "deploy") and str(world.sv / "deploy" / "scripts") in " ".join(unit["ProgramArguments"]), name
    assert (world.sv / "deploy").is_symlink() == (world.kind == "link")
    assert _g(world.sv / "deploy", "rev-parse", "HEAD") == (world.first if world.kind == "link" else world.second)
    assert _g(world.ev / "deploy", "rev-parse", "HEAD") == world.first
    for serving, home in ((True, world.sv), (False, world.ev)):
        audit = world.run("_audit_units", serving=serving, split="" if serving else "1", stub_deploy=True)
        assert audit.returncode == 0, (home, audit.stderr)
    back = world.run("uninstall_units", serving=True, stub_deploy=True)
    assert back.returncode == 0 and world.units(sv_prefix) == {}
    three = world.run("install_units", serving=False, split="0", stub_deploy=True)
    assert three.returncode == 0, three.stderr
    assert world.units(ev_prefix)["watchdog"]["EnvironmentVariables"].get("LH_EVAL_SPLIT") in (None, "", "0")
