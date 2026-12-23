"""One switch moves the eval and the serving home and rolls both back; a manual update runs the same code under the same lock. #2553."""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import types
from contextlib import ExitStack
from pathlib import Path

import pytest
from test_deploy_1506 import _Done, _commit, _deploys, _git, _queue, _schema, _worker_runs, alerts, posix, world  # noqa: F401

from harness import deploy, deploy_switch, interactive, paths, proc_identity, serving_link, serving_release, serving_update
from harness import deploy_state as ds
from harness import memory_store as ms
from harness import workqueue as wq
from harness.commands import deploy as deploy_cmd
from tests import conftest

SCHEMA = 112
STEP = """import os, sys
name, here = sys.argv[1], os.path.basename(os.getcwd())
link = os.path.basename(os.path.realpath(os.path.join(os.environ["LOCALHARNESS_HOME"], "deploy")))
env = os.environ
open(env["STEP_LOG"], "a").write(f"{name} in {here} link={link} role={env.get('LH_ROLE')} sweep={env.get('LH_DEPLOY_DURING_SWEEP', '')}\\n")
hit = lambda key: f"{name}@{here}" in env.get(key, "").split() or (here != "5-aaa" and f"{name}@new" in env.get(key, "").split())
if hit("HANG"):
    import subprocess, time
    kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    open(env["STEP_LOG"] + ".pid", "w").write(str(kid.pid))
    time.sleep(120)
sys.exit(2 if hit("RC2") else 1 if hit("FAIL") else 0)
"""
RUNNER = """import sys
from pathlib import Path
from harness import serving_update
argv = lambda n: [sys.executable, sys.argv[2], n]
steps = serving_update.Steps(probe=argv("probe"), interactive=argv("interactive"), lan=argv("lan"), nodes=argv("nodes"),
                             install=argv("install"), audit=argv("audit"), lanes=argv("lanes"), smoke=argv("smoke"), alert=argv("alert"))
checks = serving_update.Checks(gate=lambda h: "", loops=lambda h: [], env_problem=lambda p: "", schema=lambda: 112, held=lambda: "",
                               in_flight=lambda: 0, deploying=lambda: "", split=lambda *a: "")
serving_update.update(Path(sys.argv[1]), steps=steps, checks=checks)
"""
REPO = Path(__file__).resolve().parent.parent
RELEASE_SCRIPTS = "scripts"


def _empty_scripts(s) -> None:
    for entry in (s.old / RELEASE_SCRIPTS).iterdir():
        entry.unlink()


def _release(root: Path, name: str, schema: int = SCHEMA) -> Path:
    d = root / name
    (d / "scripts").mkdir(parents=True)
    (d / "harness" / "memory_store").mkdir(parents=True)
    (d / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
    (d / "scripts" / "launchd.sh").write_text("#!/bin/bash\n# LH_EVAL_SPLIT\n", encoding="utf-8")
    (d / "harness" / "memory_store" / "schema.py").write_text(f"SCHEMA_VERSION = {schema}\n", encoding="utf-8")
    return d


def _point(link: Path, to: Path) -> None:
    link.unlink(missing_ok=True)
    link.symlink_to(to)


@pytest.fixture(autouse=True)
def _no_switch_env():
    deploy_switch._ENV0.clear()


def _plant(tmp_path, monkeypatch):
    """Serving steps that log where they ran and which release the link named, and checks that see nothing wrong."""
    script, log = tmp_path / "step.py", tmp_path / "steps.log"
    script.write_text(STEP, encoding="utf-8")
    monkeypatch.setenv("STEP_LOG", str(log))
    for var in ("FAIL", "HANG", "RC2"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(serving_update, "POLL_S", 0.0)

    def argv(name):
        return [sys.executable, str(script), name]

    steps = serving_update.Steps(probe=argv("probe"), interactive=argv("interactive"), interactive_old=argv("interactive-old"),
                                 lan=argv("lan"), nodes=argv("nodes"), install=argv("install"), audit=argv("audit"),
                                 lanes=argv("lanes"), smoke=argv("smoke"), alert=argv("alert"))
    calls = []

    def seen(name, value):
        def check(*_a):
            calls.append(name)
            return value
        return check

    checks = serving_update.Checks(gate=seen("gate", ""), loops=seen("loops", []), env_problem=seen("env", ""),
                                   schema=seen("schema", SCHEMA), held=seen("held", ""), in_flight=seen("lanes", 0),
                                   deploying=seen("deploying", ""), split=seen("split", ""))
    return steps, checks, calls, log, script


@pytest.fixture
def split(tmp_path, monkeypatch):
    """An eval home on release 7-bbb and a serving home on 5-aaa, with 6-ccc between them."""
    ev = paths.home()
    sv = ev.with_name(ev.name + "-serving")
    root = ev / "releases"
    old, mid, new = (_release(root, n) for n in ("5-aaa", "6-ccc", "7-bbb"))
    _point(ev / "deploy", new)
    sv.mkdir()
    (sv / "role").write_text("serving\n", encoding="utf-8")
    _point(sv / "deploy", old)
    steps, checks, calls, log, script = _plant(tmp_path, monkeypatch)
    return types.SimpleNamespace(ev=ev, sv=sv, root=root, old=old, mid=mid, new=new, steps=steps, checks=checks, calls=calls,
                                 log=log, script=script,
                                 lines=lambda: log.read_text(encoding="utf-8").splitlines() if log.exists() else [],
                                 serving=lambda: (sv / "deploy").resolve().name)


def PREFLIGHT(release):
    return [f"{name} in {release}" for name in ("probe", "interactive", "lan", "nodes")]


def _steps_of(split) -> list[str]:
    return [ln.split(" link=")[0] for ln in split.lines()]


def _record(split) -> dict:
    return json.loads((split.sv / deploy_switch.SERVING_RECORD).read_text(encoding="utf-8"))


# --- the manual move: one lock, every refusal read first, the same forward and rollback as a deploy ---

def test_an_update_checks_every_refusal_first_then_moves_the_link_reinstalls_and_verifies(split, monkeypatch):
    monkeypatch.setenv("LH_DEPLOY_DURING_SWEEP", "1")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.UPDATED and split.serving() == "7-bbb"
    assert split.calls[:7] == ["deploying", "gate", "env", "loops", "schema", "lanes", "held"]
    assert _steps_of(split) == [*PREFLIGHT("7-bbb"), *PREFLIGHT("5-aaa"), "install in 7-bbb", "audit in 7-bbb", "lanes in 7-bbb",
                                "smoke in 7-bbb"]
    assert all(" link=5-aaa " in ln for ln in split.lines()[:8]) and all(" link=7-bbb " in ln for ln in split.lines()[8:])
    assert all("role=serving sweep=" in ln and not ln.endswith("sweep=1") for ln in split.lines())
    assert _record(split)["outcome"] == "updated"


def test_an_update_on_the_current_release_does_nothing(split):
    _point(split.sv / "deploy", split.new)
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.CURRENT and split.lines() == [] and "lanes" not in split.calls


def test_the_installing_step_is_reinstall_never_install_or_uninstall():
    argv = serving_update.Steps().install
    assert argv[-1] == "reinstall" and "install" not in argv and "uninstall" not in argv


REFUSALS = {
    "gate": lambda s: setattr(s.checks, "gate", lambda _h: "the live gate refuses a home that is not live"),
    "install env": lambda s: setattr(s.checks, "env_problem", lambda _p: "no recorded install environment"),
    "discover loop": lambda s: setattr(s.checks, "loops", lambda _h: [{"what": "discover loop", "pid": 4, "started": 0, "commit": ""}]),
    "deploy switching": lambda s: setattr(s.checks, "deploying", lambda: "deploy 9 is switching the eval home"),
    "store ahead": lambda s: setattr(s.checks, "schema", lambda: SCHEMA + 1),
    "store unreadable": lambda s: setattr(s.checks, "schema", lambda: None),
    "previous release pruned": _empty_scripts,
    "target unbuilt": lambda s: (s.new / "scripts" / "launchd.sh").unlink(),
    "eval link outside releases": lambda s: _point(s.ev / "deploy", s.sv),
}


@pytest.mark.parametrize("why", REFUSALS)
def test_a_refusal_the_reinstall_or_its_rollback_would_meet_stops_the_update_before_anything_moves(split, why):
    REFUSALS[why](split)
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.REFUSED, got
    assert split.lines() == [] and split.serving() == "5-aaa" and not (split.sv / deploy_switch.SERVING_RECORD).exists()


def test_a_probe_the_rollbacks_release_would_fail_refuses_before_the_link_moves(split, monkeypatch):
    monkeypatch.setenv("FAIL", "probe@5-aaa")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.REFUSED and "nothing was stopped" in got["detail"]
    assert _steps_of(split) == [*PREFLIGHT("7-bbb"), "probe in 5-aaa"] and split.serving() == "5-aaa"


@pytest.mark.parametrize("name, release", [("interactive", "7-bbb"), ("lan", "7-bbb"), ("nodes", "7-bbb"),
                                           ("interactive", "5-aaa"), ("lan", "5-aaa"), ("nodes", "5-aaa")])
def test_a_check_reinstall_ends_on_is_read_from_both_releases_before_anything_stops(split, monkeypatch, name, release):
    monkeypatch.setenv("FAIL", f"{name}@{release}")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.REFUSED and "nothing was stopped" in got["detail"] and split.serving() == "5-aaa"
    assert not any(ln.startswith(("install", "audit", "smoke", "lanes")) for ln in _steps_of(split))


@pytest.mark.gauntlet("a-wait-with-no-deadline-owner-or-end-state", site="harness/serving_update.py:_wait")
def test_a_gateway_that_never_goes_idle_refuses_with_nothing_stopped_and_one_that_does_goes_on(split):
    left = {"n": 3}

    def lanes():
        left["n"] -= 1
        return max(left["n"], 0)

    split.checks.in_flight = lanes
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks, clock=lambda: 1.0, sleep=lambda _s: None)
    assert got["outcome"] == serving_update.UPDATED
    split.checks.in_flight = lambda: 2
    _point(split.sv / "deploy", split.old)
    split.log.unlink()
    clock = iter(range(0, 100_000, 400))
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks, clock=lambda: float(next(clock)), sleep=lambda _s: None)
    assert got["outcome"] == serving_update.REFUSED and "not idle" in got["detail"] and "nothing was stopped" in got["detail"]
    assert split.serving() == "5-aaa" and split.lines() == []


def test_a_gateway_that_will_not_say_counts_as_busy(split):
    split.checks.in_flight = lambda: None
    assert "will not say" in serving_update.quiet(split.checks)


@pytest.mark.parametrize("failing", ["install@7-bbb", "audit@7-bbb", "lanes@7-bbb", "smoke@7-bbb"])
def test_a_failed_check_after_the_move_puts_the_previous_release_back_and_alerts(split, monkeypatch, failing):
    monkeypatch.setenv("FAIL", failing)
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.ROLLED_BACK and split.serving() == "5-aaa"
    assert _steps_of(split)[-4:] == ["install in 5-aaa", "audit in 5-aaa", "smoke in 5-aaa", "alert in 5-aaa"]
    assert _record(split)["outcome"] == "rolled back"


def test_a_rollback_that_fails_too_says_the_serving_home_is_broken(split, monkeypatch):
    monkeypatch.setenv("FAIL", "smoke@7-bbb install@5-aaa")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.BROKEN and "rollback to 5-aaa failed too" in got["detail"]
    assert _steps_of(split)[-1] == "alert in 5-aaa" and _record(split)["outcome"] == "broken"


@pytest.mark.gauntlet("a-deploy-runs-two-releases-at-once", site="harness/serving_update.py:plan:one-sided")
def test_a_previous_release_that_cannot_read_the_store_is_not_put_back(split, monkeypatch):
    (split.old / "harness" / "memory_store" / "schema.py").write_text(f"SCHEMA_VERSION = {SCHEMA - 1}\n", encoding="utf-8")
    monkeypatch.setenv("FAIL", "smoke@7-bbb")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.KEPT and split.serving() == "7-bbb"
    assert "install in 5-aaa" not in _steps_of(split) and "cannot read the store" in got["detail"]


def test_the_environment_drops_the_sweep_override_and_the_eval_homes_install_record_and_names_the_serving_role(split, monkeypatch):
    monkeypatch.setenv("LH_DEPLOY_DURING_SWEEP", "1")
    monkeypatch.setenv("LH_DEPLOY", "/elsewhere")
    (split.sv / "install.env").write_text("MARK=serving\n", encoding="utf-8")
    sv = serving_update.move(split.ev, split.sv, split.new, split.old, split.steps)
    got = deploy_switch.serving_env(sv, base={**os.environ, "MARK": "eval"})
    assert "LH_DEPLOY_DURING_SWEEP" not in got and "LH_DEPLOY" not in got and got["MARK"] == "serving"
    assert (got["LH_ROLE"], got[paths.ENV_VAR], got[paths.EVAL_HOME_ENV]) == ("serving", str(split.sv), str(split.ev))


def test_a_migrating_deploy_the_serving_release_cannot_read_is_refused_and_names_the_command(split):
    got = serving_update.schema_problem(SCHEMA, SCHEMA + 1, split.ev, "abc123")
    assert "speaks 112" in got and "soh deploy now abc123 --with-serving" in got
    assert serving_update.schema_problem(SCHEMA, SCHEMA, split.ev) == ""
    (split.sv / "role").unlink()
    assert serving_update.schema_problem(SCHEMA, SCHEMA + 1, split.ev) == ""


# --- A: a preflight writes nothing and cannot change a venv ---

def test_a_read_only_preflight_reads_the_interactive_plan_and_never_writes_or_clears_it(monkeypatch):
    seen = []
    monkeypatch.setattr(interactive, "plan_now", lambda **kw: seen.append(kw) or {"lanes": {}, "skipped": {}})
    monkeypatch.setattr(interactive, "write", lambda plan: seen.append("write"))
    monkeypatch.setattr(interactive, "clear", lambda: seen.append("clear"))
    for ok in (True, False):
        monkeypatch.setattr(interactive, "check_here", lambda plan, ok=ok: (ok, "said"))
        assert interactive.main(["verify"]) == (0 if ok else 1)
    assert seen == [{}, {}] and "write" not in seen and "clear" not in seen


def test_the_preflight_asks_for_verify_with_no_sync_and_a_release_without_verify_is_asked_to_plan(split, monkeypatch):
    argv = serving_update.Steps().interactive
    assert argv[-1] == "verify" and "--no-sync" in argv and "--no-sync" in serving_update.Steps().nodes
    assert serving_update.Steps().interactive_old[-1] == "plan"
    monkeypatch.setenv("RC2", "interactive@5-aaa")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.UPDATED and "interactive-old in 5-aaa" in _steps_of(split)
    assert "interactive-old in 7-bbb" not in _steps_of(split)
    monkeypatch.setenv("FAIL", "interactive-old@5-aaa")
    monkeypatch.setenv("RC2", "interactive@5-aaa")
    _point(split.sv / "deploy", split.old)
    split.log.unlink()
    split.steps.interactive_old[-1] = "interactive"
    again = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert again["outcome"] == serving_update.REFUSED and split.serving() == "5-aaa"


# --- one switch over both homes ---

def _green_sha(sha):
    return True, f"local-gate passed for {sha[:12]}"


def _inline(path, release):
    deploy_switch.switch(path)
    return "inline"


def _runs(job, world, spawn=_inline):
    """What the worker does with a claimed deploy job: run its command here, as the queue's worker settles it."""
    def popen(argv, cwd=None, stdout=None, stderr=None, env=None):
        at = len(argv) - 1 - argv[::-1].index("run")
        return _Done(deploy.run(argv[at + 1], job["id"], link=world["link"], steps=world["steps"], spawn=spawn,
                                sleep=lambda _s: None, with_serving="--with-serving" in argv))
    got = wq.run_one(job, popen=popen)
    wq.settle_deploys()
    return got


def _serving_world(world, tmp_path, monkeypatch):
    """A serving home on 5-aaa, which speaks the store's current schema; its steps log into the eval steps' log, so one file orders both homes."""
    steps, checks, calls, log, script = _plant(tmp_path, monkeypatch)
    monkeypatch.setenv("STEP_LOG", str(world["log"]))
    sv = paths.home().with_name(paths.home().name + "-serving")
    sv.mkdir()
    (sv / "role").write_text("serving\n", encoding="utf-8")
    _point(sv / "deploy", _release(paths.home() / "releases", "5-aaa", ms.SCHEMA_VERSION))
    world["steps"].serving_steps, world["steps"].serving_checks = steps, checks
    return types.SimpleNamespace(sv=sv, steps=steps, checks=checks, calls=calls, log=world["log"])


MIGRATES = {"harness/memory_store/schema.py": f"SCHEMA_VERSION = {ms.SCHEMA_VERSION + 1}\n"}


def _flagged(world, files=None, spawn=_inline):
    _commit(world["work"], files if files is not None else MIGRATES, "next")
    job = deploy.poll(src=world["link"], green=_green_sha, environ={}, with_serving=True)["queued"]
    return job, _runs(job, world, spawn)


def _lines(world) -> list[str]:
    return world["log"].read_text(encoding="utf-8").splitlines()


def _planted_table() -> bool:
    c = sqlite3.connect(ms.db_path())
    try:
        return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='planted_by_migration'").fetchone())
    finally:
        c.close()


@pytest.mark.sqlite_store
@posix
def test_a_flagged_deploy_is_one_switch_eval_first_then_serving_and_no_sweep_override_reaches_the_serving_steps(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    world["steps"].migrate = ["true"]
    _flagged(world)
    d = _deploys()[0]
    rec = deploy._read(deploy.record_path(d["id"]))
    assert d["outcome"] == deploy.DEPLOYED and rec["stage"] == ds.DEPLOYED
    new = Path(rec["release"]).name
    got = [ln.split(" link=")[0] for ln in _lines(world)]
    eval_at, serving_at = got.index(f"reinstall {new}"), got.index(f"install in {new}")
    assert eval_at < serving_at < got.index(f"smoke {new} after") < got.index(f"audit in {new}") < got.index(f"lanes in {new}")
    assert sw.sv.joinpath("deploy").resolve().name == new
    assert all("sweep=1" not in ln for ln in _lines(world) if ln.startswith(("install in", "audit in", "lanes in")))
    assert json.loads((sw.sv / deploy_switch.SERVING_RECORD).read_text(encoding="utf-8"))["outcome"] == "updated"
    assert rec["serving"]["previous"].endswith("5-aaa") and not wq.paused()


def _assert_both_back(world, sw, serving_flipped: bool, outcome: str = deploy.ROLLED_BACK):
    d = _deploys()[0]
    rec = deploy._read(deploy.record_path(d["id"]))
    assert d["outcome"] == outcome == ds.outcome_of(rec), (d["outcome"], d["detail"])
    assert world["link"].resolve() == Path(rec["previous"]).resolve()
    assert sw.sv.joinpath("deploy").resolve().name == "5-aaa"
    assert _schema() == ms.SCHEMA_VERSION and not _planted_table()
    assert wq.code_schema(sw.sv.joinpath("deploy").resolve()) == _schema()
    reinstalls = [ln for ln in _lines(world) if ln.startswith("reinstall ")]
    assert reinstalls[-1] == f"reinstall {Path(rec['previous']).name}"
    serving = [ln for ln in _lines(world) if ln.startswith("install in")]
    if serving_flipped:
        assert serving[-1].startswith("install in 5-aaa link=5-aaa"), serving
    else:
        assert serving == [] and not any(ln.startswith(("audit in", "lanes in")) for ln in _lines(world))
    assert not wq.paused()
    return rec


BROKEN_INSTALL = {"scripts/launchd.sh": 'echo "reinstall $(basename "$(pwd -P)")" >> "$DEPLOY_LOG"\nexit 1\n'}
LIVE_SMOKE = {"fail-smoke-live": "x\n"}
STAGES = {
    "eval install": (BROKEN_INSTALL, "", False),
    "eval smoke": (LIVE_SMOKE, "", True),
    "serving install": ({}, "install@new", True),
    "serving audit": ({}, "audit@new", True),
    "serving lanes": ({}, "lanes@new", True),
    "serving smoke": ({}, "smoke@new", True),
}


@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("stage", STAGES)
def test_a_failure_at_each_stage_after_the_first_flip_puts_both_links_the_store_and_both_homes_units_back(world, tmp_path, monkeypatch, stage):
    sw = _serving_world(world, tmp_path, monkeypatch)
    files, fail, flipped = STAGES[stage]
    if fail:
        monkeypatch.setenv("FAIL", fail)
    _flagged(world, {**MIGRATES, **files})
    rec = _assert_both_back(world, sw, flipped)
    assert world["log"].read_text(encoding="utf-8").count("alert deploy of") >= 1 and rec["migrated"] is True


@pytest.mark.sqlite_store
@posix
def test_a_switch_that_raises_after_the_serving_home_verified_still_rolls_both_back(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    real = deploy_switch._keep

    def keep(rec, stage, path):
        if stage == ds.VERIFIED:
            raise RuntimeError("record unwritable")
        real(rec, stage, path)
    monkeypatch.setattr(deploy_switch, "_keep", keep)
    _flagged(world)
    _assert_both_back(world, sw, True)


@pytest.mark.sqlite_store
@posix
def test_a_serving_flip_that_fails_leaves_a_home_that_never_moved_alone(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    real = deploy_switch.flip

    def flip(link, target):
        if Path(link) == sw.sv / "deploy" and "5-aaa" not in str(target):
            raise OSError("read-only filesystem")
        real(link, target)
    monkeypatch.setattr(deploy_switch, "flip", flip)
    _flagged(world)
    _assert_both_back(world, sw, False)


@pytest.mark.sqlite_store
@posix
def test_a_rollback_puts_the_serving_home_back_first_and_even_when_the_eval_half_fails_too(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    monkeypatch.setenv("FAIL", "smoke@new")
    world["steps"].install = [sys.executable, "-c", "import os,sys; open(os.environ['DEPLOY_LOG'],'a').write('reinstall '+os.path.basename(os.getcwd())+'\\n');"
                                                    "sys.exit(1 if os.path.basename(os.getcwd()).startswith('adopted-') else 0)"]
    _flagged(world)
    d = _deploys()[0]
    got = _lines(world)
    back_serving = max(i for i, ln in enumerate(got) if ln.startswith("install in 5-aaa"))
    back_eval = max(i for i, ln in enumerate(got) if ln.startswith("reinstall adopted-"))
    assert back_serving < back_eval and sw.sv.joinpath("deploy").resolve().name == "5-aaa"
    assert d["outcome"] == deploy.ROLLED_BACK and "rollback install" in d["detail"] and not wq.paused()


@pytest.mark.sqlite_store
@posix
def test_a_serving_rollback_that_fails_does_not_stop_the_eval_rollback_and_is_recorded_broken(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    monkeypatch.setenv("FAIL", "smoke@new install@5-aaa")
    _flagged(world)
    d = _deploys()[0]
    assert d["outcome"] == deploy.ROLLED_BACK and "serving home: serving rollback install exited rc 1" in d["detail"]
    assert [ln for ln in _lines(world) if ln.startswith("reinstall ")][-1].startswith("reinstall adopted-")
    assert json.loads((sw.sv / deploy_switch.SERVING_RECORD).read_text(encoding="utf-8"))["outcome"] == "broken"
    assert _schema() == ms.SCHEMA_VERSION


@pytest.mark.sqlite_store
@posix
def test_a_store_restore_that_fails_keeps_both_homes_on_the_new_release_and_names_the_command(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    world["steps"].migrate = ["true"]
    monkeypatch.setenv("FAIL", "smoke@new")
    monkeypatch.setattr(deploy_switch, "restore", lambda backup, db: (_ for _ in ()).throw(OSError("disk full")))
    _flagged(world)
    d = _deploys()[0]
    rec = deploy._read(deploy.record_path(d["id"]))
    assert ds.outcome_of(rec) == ds.FAILED_FORWARD and "soh deploy serving-update" in d["detail"]
    assert world["link"].resolve() == Path(rec["release"]).resolve() and sw.sv.joinpath("deploy").resolve() == Path(rec["release"]).resolve()
    assert sw.sv.joinpath("deploy").resolve().name != "5-aaa" and _record_of(sw)["outcome"] == "kept"
    got = _lines(world)
    assert not any(ln.startswith(("uninstall", "install in 5-aaa")) for ln in got), "the serving units are never uninstalled or reinstalled for a restore that failed"


class _RollbackKilled(BaseException):
    """A kill -9 inside the rollback."""


def _rollback_dies_at(monkeypatch, where: str):
    flip, step, sv_step, restore = deploy_switch.flip, deploy_switch._step, deploy_switch.sv_step, deploy_switch.restore

    def flipping(link, target):
        if where == "serving flip back" and "-serving" in str(link) and Path(target).name == "5-aaa":
            raise _RollbackKilled
        return flip(link, target)

    def stepping(rec, argv, cwd, timeout, log, what, **kw):
        if where == "eval reinstall" and what == "rollback install":
            raise _RollbackKilled
        return step(rec, argv, cwd, timeout, log, what, **kw)

    def sv_stepping(rec, sv, argv, cwd, log, what, *a, **kw):
        if where == "serving reinstall" and what == "serving rollback install":
            raise _RollbackKilled
        return sv_step(rec, sv, argv, cwd, log, what, *a, **kw)

    def restoring(backup, db):
        if where == "restore":
            raise _RollbackKilled
        return restore(backup, db)
    for name, fn in (("flip", flipping), ("_step", stepping), ("sv_step", sv_stepping), ("restore", restoring)):
        monkeypatch.setattr(deploy_switch, name, fn)
    return flip, step, sv_step, restore


@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("where", ["serving flip back", "restore", "serving reinstall", "eval reinstall"])
def test_a_rollback_killed_at_any_step_is_resumed_and_the_serving_units_are_never_uninstalled(world, tmp_path, monkeypatch, where):
    sw = _serving_world(world, tmp_path, monkeypatch)
    world["steps"].migrate = ["true"]
    monkeypatch.setenv("FAIL", "smoke@new")
    originals = _rollback_dies_at(monkeypatch, where)
    with pytest.raises(_RollbackKilled):
        _flagged(world)
    for name, fn in zip(("flip", "_step", "sv_step", "restore"), originals):
        monkeypatch.setattr(deploy_switch, name, fn)
    d = _deploys()[0]
    path = deploy.record_path(d["id"])
    rec = deploy._read(path)
    assert rec["stage"] in (ds.ROLLING_BACK, ds.FLIPPED_BACK, ds.RESTORED) and rec["serving"]["stage"]
    assert not any(ln.startswith(("uninstall", "bootout")) for ln in _lines(world))
    rec["resume"] = rec["stage"]
    deploy_switch.save(path, rec)
    deploy_switch._ENV0.clear()
    monkeypatch.setenv("STEP_LOG", str(world["log"]))
    done = deploy_switch.switch(path)
    assert done["outcome"] == deploy.ROLLED_BACK, done["detail"]
    assert world["link"].resolve() == Path(done["previous"]).resolve() and sw.sv.joinpath("deploy").resolve().name == "5-aaa"
    assert _schema() == ms.SCHEMA_VERSION and _record_of(sw)["outcome"] == "rolled back"
    assert [ln for ln in _lines(world) if ln.startswith("install in")][-1].startswith("install in 5-aaa")
    assert not any(ln.startswith("uninstall") for ln in _lines(world))


@pytest.mark.sqlite_store
@posix
def test_a_refused_serving_reinstall_after_the_restore_leaves_the_link_on_the_release_the_units_should_run_and_says_how_to_start_them(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    world["steps"].migrate = ["true"]
    monkeypatch.setenv("FAIL", "smoke@new install@5-aaa")
    restore = deploy_switch.restore

    def logged(backup, db):
        with open(world["log"], "a", encoding="utf-8") as fh:
            fh.write("restore\n")
        return restore(backup, db)
    monkeypatch.setattr(deploy_switch, "restore", logged)
    _flagged(world)
    got = _lines(world)
    assert got.index("restore") < min(i for i, ln in enumerate(got) if ln.startswith("install in 5-aaa"))
    d = _deploys()[0]
    assert d["outcome"] == deploy.ROLLED_BACK and "serving rollback install exited rc 1" in d["detail"] and "reinstall" in d["detail"] and "reboot" in d["detail"]
    assert sw.sv.joinpath("deploy").resolve().name == "5-aaa" and _record_of(sw)["outcome"] == "broken"
    assert not any(ln.startswith("uninstall") for ln in got) and _schema() == ms.SCHEMA_VERSION


def _record_of(sw) -> dict:
    return json.loads((sw.sv / deploy_switch.SERVING_RECORD).read_text(encoding="utf-8"))


def test_a_flip_begun_and_not_seen_to_land_counts_as_moved_only_if_the_link_says_so(split):
    sv = serving_update.move(split.ev, split.sv, split.new, split.old, split.steps)
    assert not deploy_switch.moved(sv)
    sv["stage"] = "flipping"
    assert not deploy_switch.moved(sv)
    _point(split.sv / "deploy", split.new)
    assert deploy_switch.moved(sv)


def test_the_deadline_covers_the_forward_steps_and_a_rollback_of_both_homes_for_a_flagged_deploy_only():
    plain, flagged = {}, {"serving": {"x": 1}}
    assert deploy_switch.deadline(plain) == deploy_switch.SWITCH_DEADLINE_S
    forward = deploy_switch.INSTALL_TIMEOUT_S + 3 * deploy_switch.VERIFY_TIMEOUT_S
    back = deploy_switch.INSTALL_TIMEOUT_S + 2 * deploy_switch.VERIFY_TIMEOUT_S
    assert deploy_switch.deadline(flagged) >= deploy_switch.SWITCH_DEADLINE_S + max(forward, back)


# --- the unflagged deploy does not depend on the serving home ---

@pytest.mark.sqlite_store
@posix
def test_an_unflagged_deploy_runs_whatever_the_serving_home_would_say(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    sw.checks.gate = lambda _h: "refused"
    sw.checks.env_problem = lambda _p: "no recorded install environment"
    sw.checks.split = lambda *a: "not split"
    monkeypatch.setenv("FAIL", "install@new probe@new probe@5-aaa")
    job = _queue(world, {"f": "plain\n"})
    _runs(job, world)
    assert _deploys()[0]["outcome"] == deploy.DEPLOYED
    assert not any(ln.split(" ")[0] in ("install", "probe", "audit", "lanes") for ln in _lines(world))
    assert sw.sv.joinpath("deploy").resolve().name == "5-aaa"


def test_a_machine_without_a_serving_home_takes_no_lock_and_a_flagged_deploy_there_is_a_plain_one(split, tmp_path):
    (split.sv / "role").unlink()
    with ExitStack() as locks:
        assert serving_update.hold(locks, split.ev) == ""
    assert not (split.ev / serving_update.LOCK).exists()
    with open(split.log, "a", encoding="utf-8") as log:
        assert serving_update.preflight(split.new, split.ev, split.old, SCHEMA, log, split.steps, split.checks) == ""


@pytest.mark.sqlite_store
@posix
def test_a_flagged_deploy_on_a_machine_with_no_serving_home_records_no_serving_half(world):
    _commit(world["work"], {"f": "one\n"}, "one")
    job = deploy.poll(src=world["link"], green=_green_sha, environ={}, with_serving=True)["queued"]
    _runs(job, world, lambda path, release: "held")
    assert "serving" not in deploy._read(deploy.record_path(_deploys()[0]["id"]))


# --- a refusal known before the switch stops the flagged deploy with nothing changed ---

@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("known", ["install env", "gate", "probe of the serving release", "split not recorded", "release cannot split",
                                   "serving release cannot read the store"])
def test_a_serving_refusal_known_before_the_switch_stops_the_flagged_deploy_with_nothing_changed(world, tmp_path, monkeypatch, known):
    sw = _serving_world(world, tmp_path, monkeypatch)
    if known == "install env":
        sw.checks.env_problem = lambda _p: "no recorded install environment"
    elif known == "gate":
        sw.checks.gate = lambda _h: "the live gate refuses"
    elif known == "split not recorded":
        sw.checks.split = lambda *a: "install.env does not record LH_EVAL_SPLIT=1"
    elif known == "release cannot split":
        sw.checks.split = serving_update._split
        (world["link"].parent / "install.env").write_text(f"HF_HOME={world['hf']}\nLH_EVAL_SPLIT=1\n", encoding="utf-8")
    elif known == "serving release cannot read the store":
        (sw.sv / "deploy").resolve().joinpath("harness/memory_store/schema.py").write_text(f"SCHEMA_VERSION = {ms.SCHEMA_VERSION - 1}\n", encoding="utf-8")
    else:
        monkeypatch.setenv("FAIL", "probe@5-aaa")
    _, ran = _flagged(world)
    d = _deploys()[0]
    assert ran["state"] == wq.FAILED and d["outcome"] == deploy.FAILED and "would not survive this deploy" in d["detail"]
    assert d["backup"] == "" and _schema() == ms.SCHEMA_VERSION and not wq.paused()
    assert _git(world["link"], "rev-parse", "HEAD") == world["first"]
    assert not any(ln.startswith("reinstall") for ln in _lines(world)) and not any(ln.startswith(("install in", "audit in")) for ln in _lines(world))


def test_the_eval_install_record_must_name_the_split_so_no_second_watchdog_acts_on_the_gateway(split):
    (split.ev / "install.env").write_text("HF_HOME=/x\n", encoding="utf-8")
    assert "does not record LH_EVAL_SPLIT=1" in serving_update._split(split.ev, split.new, split.old)
    (split.ev / "install.env").write_text("HF_HOME=/x\nLH_EVAL_SPLIT=1\n", encoding="utf-8")
    assert serving_update._split(split.ev, split.new, split.old) == ""
    (split.old / "scripts" / "launchd.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    assert "predates the split serving role" in serving_update._split(split.ev, split.new, split.old)


@pytest.mark.sqlite_store
@posix
@pytest.mark.gauntlet("a-deploy-runs-two-releases-at-once", site="harness/serving_update.py:schema_problem:one-sided")
def test_an_unflagged_refusal_alerts_once_per_sha_and_the_poll_does_not_retry_it(world, tmp_path, monkeypatch):
    _serving_world(world, tmp_path, monkeypatch)
    job = _queue(world, MIGRATES)
    sha = job["output"]
    _runs(job, world)
    again = deploy.poll(src=world["link"], sha=sha, force=True, green=_green_sha, environ={})["queued"]
    _runs(again, world)
    assert world["log"].read_text(encoding="utf-8").count("alert deploy of") == 1
    got = deploy.poll(src=world["link"], sha=sha, green=_green_sha, environ={})
    assert got["queued"] is None and "not retried" in got["why"] and "--with-serving" in got["why"]
    assert deploy.poll(src=world["link"], sha=sha, force=True, green=_green_sha, environ={})["queued"]
    d = _deploys()[0]
    assert d["outcome"] == deploy.FAILED and f"soh deploy now {sha} --with-serving" in d["detail"] and _schema() == ms.SCHEMA_VERSION


@pytest.mark.sqlite_store
@posix
def test_the_flag_goes_with_now_and_run_only_and_belongs_to_its_one_deploy(world, tmp_path, monkeypatch):
    from harness import cli
    assert deploy_cmd.cmd_deploy(cli.build_parser().parse_args(["deploy", "poll", "--with-serving"])) == 1
    _serving_world(world, tmp_path, monkeypatch)
    _commit(world["work"], {"f": "one\n"}, "one")
    flagged = deploy.poll(src=world["link"], green=_green_sha, environ={}, with_serving=True)["queued"]
    assert flagged["argv"][-1] == "--with-serving"
    _runs(flagged, world, lambda path, release: "held")
    plain = _queue(world, {"f": "two\n"})
    assert "--with-serving" not in plain["argv"]
    _runs(plain, world, lambda path, release: "held")
    by_sha = {d["sha"]: deploy._read(deploy.record_path(d["id"])) for d in _deploys()}
    assert "serving" in by_sha[flagged["output"]] and "serving" not in by_sha[plain["output"]]


@pytest.mark.sqlite_store
@posix
def test_a_refused_newest_commit_does_not_hide_an_older_green_one(world, tmp_path, monkeypatch):
    _serving_world(world, tmp_path, monkeypatch)
    older = _commit(world["work"], {"f": "older\n"}, "older")
    newer = _commit(world["work"], MIGRATES, "newer")
    first = deploy.poll(src=world["link"], green=_green_sha, environ={})["queued"]
    assert first["output"] == newer
    _runs(first, world, lambda path, release: "held")
    got = deploy.poll(src=world["link"], green=_green_sha, environ={})
    assert got["queued"] is not None and got["queued"]["output"] == older


@pytest.mark.sqlite_store
@posix
def test_the_flag_on_a_deploy_already_queued_upgrades_it_while_pending_and_says_so_once_it_started(world):
    job = _queue(world, {"f": "two\n"})
    got = deploy.poll(src=world["link"], sha=job["output"], force=True, green=_green_sha, environ={}, with_serving=True)
    assert got["upgraded"] and got["queued"]["id"] == job["id"] and got["queued"]["argv"][-1] == "--with-serving"
    wq._claim(wq.get(job["id"]), wq.log_dir() / f"{job['id']}.log")
    plain = _queue(world, {"f": "three\n"})
    wq._claim(wq.get(plain["id"]), wq.log_dir() / f"{plain['id']}.log")
    late = deploy.poll(src=world["link"], sha=plain["output"], force=True, green=_green_sha, environ={}, with_serving=True)
    assert late["queued"] is None and "--with-serving was not applied" in late["why"]


# --- B, D, 6: the lock between a deploy and a manual update, both ways ---

def test_a_manual_update_waits_for_nothing_and_refuses_while_a_deploy_holds_the_lock(split):
    with ExitStack() as locks:
        assert serving_update.hold(locks, split.ev) == ""
        got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
        assert got["outcome"] == serving_update.REFUSED and "a serving update is running" in got["detail"]
        assert split.lines() == [] and split.serving() == "5-aaa"
    assert serving_update.update(split.ev, steps=split.steps, checks=split.checks)["outcome"] == serving_update.UPDATED


def test_a_deploy_waits_for_a_running_update_before_it_builds_and_goes_on_when_it_ends(split):
    outer, slept = ExitStack(), []
    outer.enter_context(serving_update.exclusive(split.ev))

    def sleep(s):
        slept.append(s)
        outer.close()
    with ExitStack() as locks:
        assert serving_update.hold(locks, split.ev, clock=lambda: 0.0, sleep=sleep) == "" and slept
        assert serving_update.running(split.ev)


@pytest.mark.gauntlet("a-wait-with-no-deadline-owner-or-end-state", site="harness/serving_update.py:hold")
def test_a_deploy_that_finds_an_update_still_running_after_the_wait_stops_with_nothing_changed(split):
    clock = iter(range(0, 10_000_000, 4000))
    with ExitStack() as outer, ExitStack() as locks:
        outer.enter_context(serving_update.exclusive(split.ev))
        why = serving_update.hold(locks, split.ev, clock=lambda: float(next(clock)), sleep=lambda _s: None)
    assert "a serving update is running" in why and "nothing was changed" in why and "queued again" in why


@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("flagged", [True, False])
@pytest.mark.gauntlet("a-wait-with-no-deadline-owner-or-end-state", site="harness/serving_update.py:hold")
def test_a_deploy_does_not_start_switching_during_a_manual_update_flagged_or_not(world, tmp_path, monkeypatch, flagged):
    sw = _serving_world(world, tmp_path, monkeypatch)
    monkeypatch.setattr(serving_update, "IDLE_WAIT_S", 0.0)
    monkeypatch.setattr(deploy_switch, "deadline", lambda rec: 0.0)
    switched = []
    with serving_update.exclusive(paths.home()):
        if flagged:
            _, ran = _flagged(world, MIGRATES, spawn=lambda path, release: switched.append(path) or "never")
        else:
            job = _queue(world, {"f": "plain\n"})
            ran = _runs(job, world, lambda path, release: switched.append(path) or "never")
    d = _deploys()[0]
    assert ran["state"] == wq.FAILED and d["outcome"] == deploy.FAILED and "a serving update is running" in d["detail"]
    assert world["log"].read_text(encoding="utf-8").count("alert deploy of") == 1, "the owner hears of a wait that ran out"
    assert switched == [] and d["backup"] == "" and _schema() == ms.SCHEMA_VERSION and not wq.paused()
    assert _git(world["link"], "rev-parse", "HEAD") == world["first"]
    assert sw.sv.joinpath("deploy").resolve().name == "5-aaa"


@pytest.mark.sqlite_store
@posix
def test_a_manual_update_refuses_while_a_deploy_is_switching_and_the_lock_is_free(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    world["steps"].migrate = ["true"]
    sw.checks.deploying = serving_update._deploying
    _flagged(world, MIGRATES, spawn=lambda path, release: "held")
    assert not serving_update.running(paths.home())
    got = serving_update.update(paths.home(), steps=sw.steps, checks=sw.checks)
    assert got["outcome"] == serving_update.REFUSED and "is switching the eval home" in got["detail"]
    assert sw.sv.joinpath("deploy").resolve().name == "5-aaa" and not any(ln.startswith("install in") for ln in _lines(world))


# --- E: a kill by any route stops the running step, and a resumed run never starts a second reinstall beside an orphan ---

def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _gone(pid: int, wait: float = 8.0) -> bool:
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return not _alive(pid)


def _runner(split, tmp_path, monkeypatch, hang: str):
    (tmp_path / "runner.py").write_text(RUNNER, encoding="utf-8")
    env = {**os.environ, "HANG": hang, "PYTHONPATH": str(REPO)}
    child = subprocess.Popen([sys.executable, str(tmp_path / "runner.py"), str(split.ev), str(split.script)], cwd=str(REPO), env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pidfile = Path(str(split.log) + ".pid")
    for _ in range(300):
        if pidfile.exists() and pidfile.read_text(encoding="utf-8").strip():
            return child, int(pidfile.read_text(encoding="utf-8"))
        time.sleep(0.1)
    child.kill()
    raise AssertionError("the hanging step never started")


@posix
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_killing_the_update_by_term_or_hup_kills_its_running_step_and_leaves_an_interrupted_record(split, tmp_path, monkeypatch, sig):
    child, kid = _runner(split, tmp_path, monkeypatch, "install@7-bbb")
    child.send_signal(sig)
    child.wait(timeout=conftest.CHILD_RUN_S)
    assert _gone(kid) and split.serving() == "7-bbb"
    rec = _record(split)
    assert rec["outcome"] == "" and rec["previous"].endswith("5-aaa") and serving_release.report(split.ev)["interrupted"]
    assert not serving_update.running(split.ev)


@posix
def test_a_rerun_after_a_kill_nine_kills_the_orphaned_step_before_it_starts_another_reinstall(split, tmp_path, monkeypatch):
    child, kid = _runner(split, tmp_path, monkeypatch, "install@7-bbb")
    child.kill()
    child.wait(timeout=conftest.CHILD_RUN_S)
    assert _alive(kid) and _record(split)["step"]["what"] == "serving install"
    step_pid = _record(split)["step"]["identity"]["pid"]
    assert _alive(step_pid)
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.UPDATED and _gone(step_pid) and _gone(kid)
    assert _record(split)["previous"].endswith("5-aaa") and _record(split)["step"] == ""


@posix
def test_a_resumed_switchs_serving_rollback_kills_an_orphan_step_first(split, tmp_path):
    orphan = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
    try:
        sv = serving_update.move(split.ev, split.sv, split.new, split.old, split.steps)
        deploy_switch.sv_save(sv, stage="installed", step={"identity": proc_identity.identity(orphan.pid), "what": "serving install"})
        sv.pop("step")
        rec = {"serving": sv, "id": 4, "sha": "a" * 40}
        with open(tmp_path / "log", "w", encoding="utf-8") as log:
            assert deploy_switch.serving_reinstall(rec, log, time.monotonic() + 60) == ""
        assert orphan.wait(timeout=conftest.CHILD_RUN_S) is not None and _steps_of(split) == ["install in 5-aaa"]
    finally:
        orphan.kill()
        orphan.wait()


# --- F: an interrupted move never becomes the release a later one goes back to ---

def test_an_interrupted_move_keeps_the_release_that_verified_as_the_one_to_go_back_to(split, monkeypatch):
    def interrupted(*_a, **_k):
        raise KeyboardInterrupt()
    monkeypatch.setattr(deploy_switch, "sv_step", interrupted)
    with pytest.raises(KeyboardInterrupt):
        serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert split.serving() == "7-bbb" and serving_release.previous_of(split.sv).name == "5-aaa"
    assert {p.name for p in serving_release.linked(split.ev)} == {"5-aaa", "7-bbb"}
    newer = _release(split.root, "8-ddd")
    sv = serving_update.move(split.ev, split.sv, newer, serving_release.previous_of(split.sv), split.steps)
    assert Path(sv["previous"]).name == "5-aaa"


@pytest.mark.sqlite_store
@posix
def test_a_flagged_deploy_after_an_interrupted_update_goes_back_to_the_release_that_verified(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    half = _release(paths.home() / "releases", "6-half", ms.SCHEMA_VERSION)
    ok = (sw.sv / "deploy").resolve()
    _point(sw.sv / "deploy", half)
    (sw.sv / deploy_switch.SERVING_RECORD).write_text(json.dumps({"target": str(half), "previous": str(ok), "stage": "flipped", "outcome": ""}), encoding="utf-8")
    monkeypatch.setenv("FAIL", "smoke@new")
    _flagged(world)
    rec = deploy._read(deploy.record_path(_deploys()[0]["id"]))
    assert rec["serving"]["previous"] == str(ok)
    assert sw.sv.joinpath("deploy").resolve() == ok and _schema() == ms.SCHEMA_VERSION


@pytest.mark.parametrize("outcome, current", [("", False), ("kept", False), ("broken", False), ("updated", True), ("rolled back", True)])
def test_an_update_that_was_kept_or_broken_or_interrupted_runs_again_though_the_link_is_on_the_target(split, outcome, current):
    _point(split.sv / "deploy", split.new)
    (split.sv / deploy_switch.SERVING_RECORD).write_text(json.dumps({"outcome": outcome, "stage": "flipped", "target": str(split.new), "previous": str(split.old)}), encoding="utf-8")
    assert serving_update.plan(split.ev, split.checks).current is current


def test_a_rerun_after_kept_keeps_the_original_previous_release(split, monkeypatch):
    (split.old / "harness" / "memory_store" / "schema.py").write_text(f"SCHEMA_VERSION = {SCHEMA - 1}\n", encoding="utf-8")
    monkeypatch.setenv("FAIL", "smoke@7-bbb")
    first = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    again = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert (first["outcome"], again["outcome"]) == (serving_update.KEPT, serving_update.KEPT)
    assert Path(_record(split)["previous"]).name == "5-aaa" and "install in 5-aaa" not in _steps_of(split)
    monkeypatch.delenv("FAIL")
    assert serving_update.update(split.ev, steps=split.steps, checks=split.checks)["outcome"] == serving_update.UPDATED


# --- the command and the status ---

def test_the_command_exits_by_outcome(monkeypatch):
    for outcome, rc in ((serving_update.UPDATED, 0), (serving_update.CURRENT, 0), (serving_update.NONE, 0), (serving_update.REFUSED, 1),
                        (serving_update.KEPT, 1), (serving_update.ROLLED_BACK, 1), (serving_update.BROKEN, 1)):
        monkeypatch.setattr(serving_update, "update", lambda o=outcome: {"outcome": o, "detail": "d"})
        assert deploy_cmd.cmd_deploy(types.SimpleNamespace(action="serving-update", sha="")) == rc


def test_the_command_with_no_serving_home_says_there_is_nothing_to_update_and_succeeds(split):
    (split.sv / "role").unlink()
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.NONE and got["outcome"] in serving_update.OK and split.lines() == []


def test_the_status_line_names_an_interrupted_move_and_the_command(split):
    deploy_switch.sv_save({"home": str(split.sv), "target": str(split.new), "previous": str(split.old), "stage": "flipped", "outcome": ""})
    said = serving_release.line(serving_release.report(split.ev))
    assert "soh deploy serving-update" in said and "stopped at flipped" in said


# --- the live serving `deploy` is a git worktree launchd.sh made, not a link ---

def _g(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def real(tmp_path, monkeypatch):
    """Releases and the serving `deploy` as launchd.sh makes them (git worktree add --detach of one repo), serving on the oldest commit."""
    src = tmp_path / "src"
    subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
    _g(src, "config", "user.email", "t@example.invalid")
    _g(src, "config", "user.name", "t")
    shas = []
    for n in (1, 2, 3):
        (src / "scripts").mkdir(exist_ok=True)
        (src / "scripts" / "launchd.sh").write_text(f"#!/bin/bash\n# LH_EVAL_SPLIT {n}\n", encoding="utf-8")
        (src / "harness" / "memory_store").mkdir(parents=True, exist_ok=True)
        (src / "harness" / "memory_store" / "schema.py").write_text(f"SCHEMA_VERSION = {SCHEMA}\n", encoding="utf-8")
        _g(src, "add", "-A")
        _g(src, "commit", "-q", "-m", f"c{n}")
        shas.append(_g(src, "rev-parse", "HEAD"))
    ev = paths.home()
    sv = ev.with_name(ev.name + "-serving")
    sv.mkdir()
    (sv / "role").write_text("serving\n", encoding="utf-8")
    rels = []
    for n, sha in enumerate(shas, 5):
        rel = ev / "releases" / f"{n}-{sha[:12]}"
        rel.parent.mkdir(exist_ok=True)
        _g(src, "worktree", "add", "-q", "--detach", str(rel), sha)
        (rel / ".venv" / "bin").mkdir(parents=True)
        (rel / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
        rels.append(rel)
    _point(ev / "deploy", rels[2])
    _g(src, "worktree", "add", "-q", "--detach", str(sv / "deploy"), shas[0])
    steps, checks, calls, log, script = _plant(tmp_path, monkeypatch)
    return types.SimpleNamespace(src=src, ev=ev, sv=sv, shas=shas, rels=rels, steps=steps, checks=checks, calls=calls, log=log,
                                 lines=lambda: log.read_text(encoding="utf-8").splitlines() if log.exists() else [],
                                 tools=serving_link.Tools(freeze=lambda root: ("home", {"pkg==1"})))


def test_a_flip_over_a_real_directory_refuses_without_touching_it_or_leaving_a_temporary_link(real):
    before = (real.sv / "deploy" / ".git").read_text(encoding="utf-8")
    with pytest.raises(deploy_switch.NotALink):
        deploy_switch.flip(real.sv / "deploy", real.rels[2])
    assert (real.sv / "deploy" / ".git").read_text(encoding="utf-8") == before and not (real.sv / "deploy").is_symlink()
    assert [p.name for p in real.sv.iterdir() if p.name.startswith(".deploy")] == []


def test_a_manual_update_of_a_checkout_is_refused_before_anything_runs_and_leaves_no_record_or_link(real):
    got = serving_update.update(real.ev, steps=real.steps, checks=real.checks)
    assert got["outcome"] == serving_update.REFUSED and "soh serving link" in got["detail"] and "checkout" in got["detail"]
    assert real.lines() == [] and not (real.sv / deploy_switch.SERVING_RECORD).exists()
    assert (real.sv / "deploy" / ".git").exists() and not (real.sv / "deploy").is_symlink()
    assert [p.name for p in real.sv.iterdir() if p.name.startswith(".deploy")] == []


@pytest.mark.sqlite_store
@posix
def test_a_flagged_deploy_on_a_checkout_is_refused_before_its_build_and_nothing_changes(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    (sw.sv / "deploy").unlink()
    _git(world["link"], "worktree", "add", "-q", "--detach", str(sw.sv / "deploy"), world["first"])
    before = sorted(p.name for p in deploy.releases_dir().iterdir()) if deploy.releases_dir().is_dir() else []
    _, ran = _flagged(world)
    d = _deploys()[0]
    assert ran["state"] == wq.FAILED and d["outcome"] == deploy.FAILED and "soh serving link" in d["detail"]
    assert (sorted(p.name for p in deploy.releases_dir().iterdir()) if deploy.releases_dir().is_dir() else []) == before
    assert not world["log"].exists() and _schema() == ms.SCHEMA_VERSION and not wq.paused()


# --- soh serving link: one reversible step to a link, a kept checkout, and a guarded drop ---

darwin = pytest.mark.skipif(sys.platform != "darwin", reason="the atomic exchange of a directory and a link is macOS's")


@darwin
def test_the_conversion_swaps_in_one_step_keeps_the_checkout_and_leaves_the_sha_and_the_link_right(real):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    got = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    assert got["outcome"] == serving_link.LINKED, got
    assert (real.sv / "deploy").is_symlink() and (real.sv / "deploy").resolve() == real.rels[2].resolve()
    keep = real.sv / "deploy.checkout"
    assert keep.is_dir() and not keep.is_symlink() and _g(keep, "rev-parse", "HEAD") == real.shas[2]
    assert _g(keep, "status", "--porcelain", "--untracked-files=no") == "" and str(keep) in _g(real.src, "worktree", "list")
    assert {ln.split(" in ")[0] for ln in real.lines()} == {"audit", "lanes"}
    assert json.loads((real.sv / serving_link.RECORD).read_text(encoding="utf-8"))["state"] == "linked"
    rep = serving_release.report(real.ev)
    assert rep["layout"] == "link" and rep["current"]


@darwin
def test_the_swap_never_leaves_deploy_missing(real):
    seen = []
    real_swap = serving_link.swap

    def watching(a, b):
        real_swap(a, b)
        seen.append(((real.sv / "deploy").exists(), (real.sv / "deploy").is_symlink()))
    real.tools.swap = watching
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    assert serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)["outcome"] == serving_link.LINKED
    assert seen == [(True, True)]


@darwin
@pytest.mark.parametrize("why", ["dirty", "no release at the commit", "deploy switching", "gate", "loop", "kept already there"])
def test_a_conversion_that_would_lose_something_is_refused_before_anything_moves(real, why):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    if why == "dirty":
        (real.sv / "deploy" / "scripts" / "launchd.sh").write_text("edited\n", encoding="utf-8")
    elif why == "no release at the commit":
        _g(real.sv / "deploy", "commit", "-q", "--allow-empty", "-m", "own")
    elif why == "deploy switching":
        real.checks.deploying = lambda: "deploy 9 is switching the eval home"
    elif why == "gate":
        real.checks.gate = lambda _h: "the live gate refuses"
    elif why == "loop":
        real.checks.loops = lambda _h: [{"what": "discover loop"}]
    else:
        (real.sv / "deploy.checkout").mkdir()
    got = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    assert got["outcome"] == serving_link.REFUSED, got
    assert not (real.sv / "deploy").is_symlink() and (real.sv / "deploy" / ".git").exists() and real.lines() == []


@darwin
def test_venvs_that_differ_refuse_the_conversion_and_reinstall_puts_the_units_on_the_link_instead(real):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    real.tools.freeze = lambda root: ("home", {"pkg==1"} if root.name == "deploy" else {"pkg==2"})
    got = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    assert got["outcome"] == serving_link.REFUSED and "--reinstall" in got["detail"] and not (real.sv / "deploy").is_symlink()
    real.tools.freeze = lambda root: "uv is not here"
    assert serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)["outcome"] == serving_link.REFUSED
    ok = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools, reinstall=True, clock=lambda: 0.0, sleep=lambda _s: None)
    assert ok["outcome"] == serving_link.LINKED and [ln.split(" in ")[0] for ln in real.lines()] == ["install", "audit", "lanes"]


@darwin
def test_a_conversion_whose_check_fails_is_undone_and_the_checkout_is_the_deploy_again(real, monkeypatch):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    monkeypatch.setenv("FAIL", "audit@" + real.rels[2].name)
    got = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    assert got["outcome"] == serving_link.FAILED and "undone" in got["detail"]
    assert (real.sv / "deploy" / ".git").exists() and not (real.sv / "deploy").is_symlink() and not (real.sv / "deploy.checkout").exists()
    assert _g(real.sv / "deploy", "rev-parse", "HEAD") == real.shas[2] and str(real.sv / "deploy") in _g(real.src, "worktree", "list")
    assert serving_release.report(real.ev)["layout"] == "checkout"


@darwin
def test_undo_puts_the_checkout_back_only_while_the_link_is_on_its_commit(real):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    _point(real.sv / "deploy", real.rels[1])
    got = serving_link.undo(real.ev, tools=real.tools, steps=real.steps, checks=real.checks)
    assert got["outcome"] == serving_link.REFUSED and "has moved" in got["detail"] and (real.sv / "deploy").is_symlink()
    _point(real.sv / "deploy", real.rels[2])
    got = serving_link.undo(real.ev, tools=real.tools, steps=real.steps, checks=real.checks)
    assert got["outcome"] == serving_link.UNDONE and (real.sv / "deploy" / ".git").exists() and not (real.sv / "deploy").is_symlink()
    assert not (real.sv / "deploy.checkout").exists() and serving_release.report(real.ev)["layout"] == "checkout"


@darwin
def test_drop_checkout_refuses_until_a_move_verified_on_the_link_it_is_clean_and_nothing_runs_from_it(real, monkeypatch):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    keep = real.sv / "deploy.checkout"
    monkeypatch.setattr(serving_link.holders, "holding", lambda dirs: {})
    got = serving_link.drop_checkout(real.ev, checks=real.checks)
    assert got["outcome"] == serving_link.REFUSED and "no move of the serving home has verified" in got["detail"] and keep.exists()
    _point(real.sv / "deploy", real.rels[1])
    assert serving_update.update(real.ev, steps=real.steps, checks=real.checks)["outcome"] == serving_update.UPDATED
    (keep / "scripts" / "launchd.sh").write_text("edited\n", encoding="utf-8")
    assert "local edits" in serving_link.drop_checkout(real.ev, checks=real.checks)["detail"] and keep.exists()
    _g(keep, "checkout", "-q", "--", "scripts/launchd.sh")
    monkeypatch.setattr(serving_link.holders, "holding", lambda dirs: {keep: ["pid 7 python (cwd)"]})
    assert "a process runs from" in serving_link.drop_checkout(real.ev, checks=real.checks)["detail"] and keep.exists()
    monkeypatch.setattr(serving_link.holders, "holding", lambda dirs: None)
    assert "cannot tell" in serving_link.drop_checkout(real.ev, checks=real.checks)["detail"] and keep.exists()
    monkeypatch.setattr(serving_link.holders, "holding", lambda dirs: {})
    assert serving_link.drop_checkout(real.ev, checks=real.checks)["outcome"] == serving_link.DROPPED and not keep.exists()


@darwin
def test_a_manual_update_works_on_a_converted_home(real):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[1])
    _point(real.ev / "deploy", real.rels[1])
    assert serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)["outcome"] == serving_link.LINKED
    _point(real.ev / "deploy", real.rels[2])
    real.log.unlink(missing_ok=True)
    got = serving_update.update(real.ev, steps=real.steps, checks=real.checks)
    assert got["outcome"] == serving_update.UPDATED and (real.sv / "deploy").resolve() == real.rels[2].resolve()


# --- B2: a switch that dies inside the serving half is resumed with the serving stage in the record it reads ---

class _Killed(BaseException):
    """A kill -9: nothing after it runs, and the record stays as the last save left it."""


def _dies_at(monkeypatch, where: str) -> None:
    flip, step = deploy_switch.flip, deploy_switch.sv_step

    def flipping(link, target):
        if where == "flipping" and Path(link).name == "deploy" and "-serving" in str(link):
            raise _Killed
        return flip(link, target)

    def stepping(rec, sv, argv, cwd, log, what, *a, **kw):
        if (where == "flipped" and what == "serving install") or (where == "installed" and what.endswith(" audit")):
            raise _Killed
        return step(rec, sv, argv, cwd, log, what, *a, **kw)
    monkeypatch.setattr(deploy_switch, "flip", flipping)
    monkeypatch.setattr(deploy_switch, "sv_step", stepping)
    return flip, step


@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("where", ["flipping", "flipped", "installed"])
def test_a_switch_killed_inside_the_serving_half_is_resumed_and_rolls_both_homes_and_the_store_back(world, tmp_path, monkeypatch, where):
    sw = _serving_world(world, tmp_path, monkeypatch)
    world["steps"].migrate = ["true"]
    flip, step = _dies_at(monkeypatch, where)
    with pytest.raises(_Killed):
        _flagged(world)
    monkeypatch.setattr(deploy_switch, "flip", flip)
    monkeypatch.setattr(deploy_switch, "sv_step", step)
    d = _deploys()[0]
    path = deploy.record_path(d["id"])
    rec = deploy._read(path)
    assert rec["serving"]["stage"] == where and json.loads((sw.sv / deploy_switch.SERVING_RECORD).read_text(encoding="utf-8"))["stage"] == where
    assert rec["stage"] in (ds.INSTALLED, ds.FLIPPED) and rec.get("migrated") and rec.get("backup")
    rec["resume"] = rec["stage"]
    deploy_switch.save(path, rec)
    deploy_switch._ENV0.clear()
    monkeypatch.setenv("STEP_LOG", str(world["log"]))
    done = deploy_switch.switch(path)
    assert done["outcome"] == deploy.ROLLED_BACK, done["detail"]
    assert world["link"].resolve() == Path(done["previous"]).resolve() and sw.sv.joinpath("deploy").resolve().name == "5-aaa"
    assert _schema() == ms.SCHEMA_VERSION and "store restored from" in done["detail"]
    if where == "flipping":
        assert "serving home" not in done["detail"] and not any(ln.startswith("install in") for ln in _lines(world))
        return
    assert "serving home" in done["detail"]
    assert json.loads((sw.sv / deploy_switch.SERVING_RECORD).read_text(encoding="utf-8"))["outcome"] == "rolled back"
    assert [ln for ln in _lines(world) if ln.startswith("install in")][-1].startswith("install in 5-aaa")


# --- B3: the interactive check opens the store, which a release ahead of it cannot do before its migration ---

def test_the_real_interactive_check_from_a_release_ahead_of_the_live_store_is_refused_by_the_live_store_guard(tmp_path):
    home = tmp_path / "home" / "localharness"
    (home / "rel" / ".git").mkdir(parents=True)
    (home / "deploy").symlink_to("rel")
    c = sqlite3.connect(home / "discovery.db")
    c.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
    c.execute("INSERT INTO meta VALUES('schema', ?)", (str(ms.SCHEMA_VERSION - 1),))
    c.commit()
    c.close()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LOCALHARNESS", "SOHOT", "LH_"))} | {"HOME": str(tmp_path / "home")}
    got = subprocess.run([sys.executable, "-m", "harness.interactive", "verify"], cwd=REPO, env=env, capture_output=True, text=True, timeout=conftest.CHILD_RUN_S)
    assert got.returncode != 0 and "LiveStoreRefused" in got.stderr and "is not the deploy checkout" in got.stderr
    c = sqlite3.connect(home / "discovery.db")
    assert c.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0] == str(ms.SCHEMA_VERSION - 1)
    c.close()


@pytest.mark.gauntlet("a-deploy-runs-two-releases-at-once", site="harness/serving_update.py:preflight:one-sided")
def test_a_migrating_deploys_preflight_reads_the_store_only_from_the_release_that_can_open_it(split, tmp_path):
    ahead = _release(split.root, "8-eee", SCHEMA + 1)
    with open(tmp_path / "pf.log", "w", encoding="utf-8") as log:
        assert serving_update.preflight(ahead, split.ev, split.old, SCHEMA, log, split.steps, split.checks) == ""
    assert _steps_of(split) == ["probe in 8-eee", "lan in 8-eee", "nodes in 8-eee", *PREFLIGHT("5-aaa")]


def test_an_update_after_an_interrupted_one_and_another_eval_deploy_goes_back_to_the_release_that_verified(split, monkeypatch):
    real_step = deploy_switch.sv_step

    def dies(*_a, **_k):
        raise KeyboardInterrupt()
    monkeypatch.setattr(deploy_switch, "sv_step", dies)
    with pytest.raises(KeyboardInterrupt):
        serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    monkeypatch.setattr(deploy_switch, "sv_step", real_step)
    newer = _release(split.root, "8-ddd")
    _point(split.ev / "deploy", newer)
    assert split.serving() == "7-bbb" and serving_release.previous_of(split.sv).name == "5-aaa"
    monkeypatch.setenv("FAIL", "audit@new")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.ROLLED_BACK and split.serving() == "5-aaa", got
    assert [s for s in _steps_of(split) if s.startswith("install in")][-1] == "install in 5-aaa"


def test_a_deploy_waits_out_an_update_that_runs_longer_than_the_old_fifteen_minute_wait_and_spends_no_retry(split):
    outer, now = ExitStack(), [0.0]
    outer.enter_context(serving_update.exclusive(split.ev))

    def sleep(s):
        now[0] += 100.0
        if now[0] >= 1800.0:
            outer.close()
    with ExitStack() as locks:
        assert serving_update.hold(locks, split.ev, clock=lambda: now[0], sleep=sleep) == ""
    assert now[0] >= 1800.0 > serving_update.IDLE_WAIT_S


# --- an unreadable file is not the same answer as a missing one ---

NS = "nothing-and-failed-return-the-same-value"


@pytest.mark.gauntlet(NS, site="harness/serving_release.py:read_json:except")
@pytest.mark.parametrize("raw", ["{broken", "[1, 2]"])
def test_an_unreadable_serving_record_is_not_a_link_that_never_moved(split, raw):
    path = split.sv / deploy_switch.SERVING_RECORD
    assert serving_release.record(split.sv) == {} and serving_release.previous_of(split.sv) == split.old.resolve()
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(serving_release.Unreadable):
        serving_release.previous_of(split.sv)
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.REFUSED and "cannot be read" in got["detail"] and split.serving() == "5-aaa" and split.lines() == []
    assert "prune keeps every release" in serving_release.line(serving_release.report(split.ev))
    assert deploy.prune({split.new}, split.new, room=0, holding=lambda drop: {p: [] for p in drop}) == []
    assert sorted(p.name for p in split.root.iterdir()) == ["5-aaa", "6-ccc", "7-bbb"]


def test_an_unreadable_record_of_the_conversion_is_not_a_conversion_that_never_happened(real, monkeypatch):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    if sys.platform == "darwin":
        assert serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)["outcome"] == serving_link.LINKED
    else:
        _point(real.sv / "deploy", real.rels[2])
        (real.sv / "deploy.checkout").mkdir()
        (real.sv / "deploy.checkout" / ".git").write_text("gitdir: x\n", encoding="utf-8")
    (real.sv / serving_link.RECORD).write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(serving_link.holders, "holding", lambda dirs: {})
    got = serving_link.drop_checkout(real.ev, checks=real.checks)
    assert got["outcome"] == serving_link.REFUSED and "cannot be read" in got["detail"] and (real.sv / "deploy.checkout").exists()


@pytest.mark.gauntlet(NS, site="harness/serving_update.py:refused:except")
@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/serving_update.py:mark_refused")
def test_a_refusal_is_kept_for_the_serving_release_it_met_and_a_marker_that_cannot_be_read_is_asked_again(split, monkeypatch):
    marker = serving_update._marker()
    marker.parent.mkdir(parents=True, exist_ok=True)
    assert serving_update.mark_refused("abc", "the serving release cannot read it") is True
    assert serving_update.mark_refused("abc", "again") is False and "cannot read it" in serving_update.refused("abc")
    assert serving_update.refused("other") == ""
    _point(split.sv / "deploy", split.new)
    assert serving_update.refused("abc") == "", "the serving home moved: the refusal is worked out again"
    _point(split.sv / "deploy", split.old)
    marker.write_text("{broken", encoding="utf-8")
    assert serving_update.refused("abc") == ""
    assert serving_update.mark_refused("abc", "again") is True and serving_update.refused("abc") == "again"


@pytest.mark.gauntlet(NS, site="harness/serving_update.py:role_env:chooser")
def test_the_serving_steps_get_the_eval_homes_store_backend_which_their_own_home_does_not_name(split, monkeypatch):
    from harness import store
    monkeypatch.setenv(store.BACKEND_ENV, "postgres")
    assert serving_update.role_env(split.ev, split.sv)[store.BACKEND_ENV] == "postgres"
    monkeypatch.delenv(store.BACKEND_ENV)
    (split.ev / "store.json").write_text(json.dumps({"backend": "postgres"}), encoding="utf-8")
    assert not (split.sv / "store.json").exists() and serving_update.role_env(split.ev, split.sv)[store.BACKEND_ENV] == "postgres"
    (split.ev / "store.json").unlink()
    assert serving_update.role_env(split.ev, split.sv)[store.BACKEND_ENV] == "sqlite"


# --- soh serving link on the command line ---

def _serving_cli(*argv):
    from harness import cli
    return cli.build_parser().parse_args(["serving", *argv])


def test_the_link_command_routes_its_flags_and_refuses_the_ones_that_do_not_go_with_it(monkeypatch, capsys):
    from harness.commands import serving as serving_cmd
    seen = []
    for name in ("link", "undo", "drop_checkout"):
        monkeypatch.setattr(serving_link, name, lambda *a, _n=name, **k: seen.append((_n, k)) or {"outcome": serving_link.LINKED, "detail": _n})
    assert serving_cmd.cmd_serving(_serving_cli("link")) == 0 and serving_cmd.cmd_serving(_serving_cli("link", "--reinstall")) == 0
    assert serving_cmd.cmd_serving(_serving_cli("link", "--undo")) == 0 and serving_cmd.cmd_serving(_serving_cli("link", "--drop-checkout")) == 0
    assert seen == [("link", {"reinstall": False}), ("link", {"reinstall": True}), ("undo", {}), ("drop_checkout", {})]
    assert serving_cmd.cmd_serving(_serving_cli("link", "--undo", "--drop-checkout")) == 1
    assert serving_cmd.cmd_serving(_serving_cli("--undo")) == 1 and len(seen) == 4
    monkeypatch.setattr(serving_link, "link", lambda *a, **k: {"outcome": serving_link.REFUSED, "detail": "no"})
    assert serving_cmd.cmd_serving(_serving_cli("link")) == 1


# --- order: the serving units move before the eval smoke only when a migration makes the old release meet a newer store ---

@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("migrates", [True, False])
def test_the_serving_install_comes_before_the_eval_smoke_only_with_a_migration(world, tmp_path, monkeypatch, migrates):
    sw = _serving_world(world, tmp_path, monkeypatch)
    world["steps"].migrate = ["true"]
    _flagged(world, MIGRATES if migrates else {"plain": "x\n"})
    d = _deploys()[0]
    rec = deploy._read(deploy.record_path(d["id"]))
    assert d["outcome"] == deploy.DEPLOYED and bool(rec["migrated"]) == migrates
    new = Path(rec["release"]).name
    got = [ln.split(" link=")[0] for ln in _lines(world)]
    eval_install, serving_install, eval_smoke = got.index(f"reinstall {new}"), got.index(f"install in {new}"), got.index(f"smoke {new} after")
    assert (eval_install < serving_install < eval_smoke) if migrates else (eval_install < eval_smoke < serving_install)
    assert serving_install < got.index(f"audit in {new}") and sw.sv.joinpath("deploy").resolve().name == new


@pytest.mark.sqlite_store
@posix
def test_a_migrating_flagged_deploy_waits_for_running_jobs_before_it_migrates_and_changes_nothing_when_they_outlast_it(world, tmp_path, monkeypatch):
    from harness import monitor, quiesce
    sw = _serving_world(world, tmp_path, monkeypatch)
    monkeypatch.setattr(quiesce, "QUIESCE_TIMEOUT_S", 0.05)
    monkeypatch.setattr(monitor, "alert", lambda *a, **k: None)
    real_running = wq.running_here
    monkeypatch.setattr(wq, "running_here", lambda conn=None: [*real_running(conn), {"id": 987654, "title": "a client's job", "kind": "x", "requested_by": "mcp"}])
    _flagged(world)
    d = _deploys()[0]
    assert d["outcome"] == deploy.FAILED and "nothing was migrated" in d["detail"] and "still running" in d["detail"]
    assert d["backup"] == "" and _schema() == ms.SCHEMA_VERSION and not _planted_table() and not wq.paused()
    assert sw.sv.joinpath("deploy").resolve().name == "5-aaa" and not any(ln.startswith(("reinstall", "install in")) for ln in _lines(world))


@pytest.mark.sqlite_store
def test_the_queue_quiet_before_a_migration_asks_batch_jobs_to_pause_and_waits_only_for_a_job_a_client_waits_on(world, monkeypatch):
    from harness import monitor, queue_pause, quiesce
    monkeypatch.setattr(quiesce, "QUIESCE_TIMEOUT_S", 0.05)
    monkeypatch.setattr(monitor, "alert", lambda *a, **k: None)
    batch = {"id": 987655, "title": "a sweep", "kind": "x", "requested_by": "", "argv": ["evals.run"]}
    client = {"id": 987656, "title": "a client's job", "kind": "x", "requested_by": "mcp", "argv": []}
    asked = []
    monkeypatch.setattr(queue_pause, "ask_batch_to_pause", lambda **k: asked.append(k))
    monkeypatch.setattr(wq, "running_here", lambda conn=None: [batch])
    assert deploy._queue_quiet(5) == "" and asked == [{"skip": 5, "why": "a deploy of the serving home"}]
    queue_pause.resume()
    monkeypatch.setattr(wq, "running_here", lambda conn=None: [batch, client, {"id": 5, "kind": "deploy", "requested_by": "mcp"}])
    why = deploy._queue_quiet(5)
    assert "still running" in why and "nothing was migrated" in why and not wq.paused()


@pytest.mark.sqlite_store
def test_a_store_error_inside_the_queue_quiet_poll_fails_the_wait_whole_and_leaves_the_queue_unpaused(world, monkeypatch):
    from harness import queue_pause
    monkeypatch.setattr(queue_pause, "ask_batch_to_pause", lambda **k: [])

    def running(conn=None):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(wq, "running_here", running)
    why = deploy._queue_quiet(5)
    assert "cannot be read" in why and "nothing was migrated" in why and not wq.paused()


@pytest.mark.sqlite_store
def test_ask_batch_to_pause_asks_the_evals_of_each_running_measurement_job_but_the_deploys_own_and_not_a_job_that_is_no_measurement(world, monkeypatch):
    from harness import job_procs, queue_pause
    sweep = {"id": 987657, "kind": "x", "requested_by": "", "argv": ["python", "-m", "evals.run"]}
    other = {"id": 987658, "kind": "x", "requested_by": "", "argv": ["sleep", "5"]}
    own = {"id": 987659, "kind": "x", "requested_by": "", "argv": ["evals.run"]}
    monkeypatch.setattr(wq, "running_here", lambda conn=None: [sweep, other, own])
    monkeypatch.setattr(job_procs, "_pid_of", lambda job_id: os.getpid())
    got = queue_pause.ask_batch_to_pause(skip=987659, evals=lambda pid: [os.getpid()], signal_=0)
    assert len(got) == 1 and "job 987657" in got[0] and "asked to pause" in got[0]
    assert job_procs._deploy_flag(987657).exists() and not job_procs._deploy_flag(987658).exists() and not job_procs._deploy_flag(987659).exists()


@pytest.mark.sqlite_store
def test_a_quiesce_whose_poll_fails_lifts_the_pause_it_took(world):
    from harness import quiesce

    def poll():
        raise sqlite3.OperationalError("database is locked")
    with pytest.raises(sqlite3.OperationalError):
        quiesce.quiesce(is_running=poll)
    assert not wq.paused()


# --- the lock names its holder, and a suspended holder is not waited for ---

@pytest.mark.gauntlet(NS, site="harness/serving_update.py:lock_holder:except")
def test_a_busy_lock_names_the_pid_and_command_of_its_holder_and_a_suspended_one_is_not_waited_for(split, monkeypatch):
    seen, outer = [], ExitStack()
    outer.enter_context(serving_update.exclusive(split.ev))
    try:
        record = json.loads(serving_update._holder_file(split.ev).read_text(encoding="utf-8"))
        assert record["pid"] == os.getpid() and record["cmd"]
        with ExitStack() as locks:
            slept = []

            def sleep(s):
                slept.append(s)
                if len(slept) == 2:
                    raise _Killed
            with pytest.raises(_Killed):
                serving_update.hold(locks, split.ev, clock=lambda: 0.0, sleep=sleep, say=seen.append)
        assert len(seen) == 1 and f"pid {os.getpid()}" in seen[0] and "running" in seen[0]
        monkeypatch.setattr(proc_identity, "stopped", lambda pid: True)
        with ExitStack() as locks:
            why = serving_update.hold(locks, split.ev, clock=lambda: 0.0, sleep=lambda _s: pytest.fail("a suspended holder is waited for"))
        assert "stopped (suspended)" in why and f"pid {os.getpid()}" in why and "nothing was changed" in why
    finally:
        outer.close()
    assert not serving_update._holder_file(split.ev).exists() and serving_update.lock_holder(split.ev) == ""
    serving_update._holder_file(split.ev).write_text("{broken", encoding="utf-8")
    assert "cannot be read" in serving_update.lock_holder(split.ev)
    serving_update._holder_file(split.ev).write_text(json.dumps({"pid": 2 ** 22 + 1, "cmd": "gone"}), encoding="utf-8")
    assert "no longer running" in serving_update.lock_holder(split.ev)
    monkeypatch.setattr(proc_identity, "stopped", lambda pid: None)
    serving_update._holder_file(split.ev).write_text(json.dumps({"pid": os.getpid(), "cmd": "me"}), encoding="utf-8")
    assert "state unknown" in serving_update.lock_holder(split.ev)


@posix
def test_the_link_command_takes_term_and_hup_as_the_update_does(real):
    import signal
    hup = getattr(signal, "SIGHUP")
    seen = []
    real.checks.gate = lambda _h: seen.append((signal.getsignal(signal.SIGTERM), signal.getsignal(hup))) or "stop here"
    before = (signal.getsignal(signal.SIGTERM), signal.getsignal(hup))
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    assert serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)["outcome"] == serving_link.REFUSED
    assert seen == [(deploy_switch._on_term, deploy_switch._on_term)] and (signal.getsignal(signal.SIGTERM), signal.getsignal(hup)) == before


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="the process walk is darwin's and linux's")
def test_a_process_scan_that_outlasts_its_timeout_says_it_cannot_tell(tmp_path):
    from harness import holders
    ticks = iter(range(0, 100_000, 100))
    assert holders.holding([tmp_path], timeout=150.0, clock=lambda: float(next(ticks))) is None


# --- soh serving link: a run killed at any step is finished by running the same command again ---

@darwin
def test_a_rename_that_fails_after_the_swap_swaps_back_and_says_so(real, monkeypatch):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    monkeypatch.setattr(serving_link.os, "rename", lambda a, b: (_ for _ in ()).throw(OSError("busy")))
    got = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    assert got["outcome"] == serving_link.REFUSED and "swap was undone and nothing moved" in got["detail"]
    assert (real.sv / "deploy" / ".git").exists() and not (real.sv / "deploy").is_symlink() and not (real.sv / ".deploy.link").exists()
    assert _g(real.sv / "deploy", "rev-parse", "HEAD") == real.shas[2]


@darwin
def test_a_rename_and_the_swap_back_that_both_fail_report_where_the_checkout_is_and_a_rerun_finishes(real, monkeypatch):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    real_swap, real_rename, calls = real.tools.swap, os.rename, []

    def swap(a, b):
        calls.append(1)
        if len(calls) > 1:
            raise OSError("no swap")
        real_swap(a, b)
    real.tools.swap = swap
    monkeypatch.setattr(serving_link.os, "rename", lambda a, b: (_ for _ in ()).throw(OSError("busy")))
    got = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    assert got["outcome"] == serving_link.FAILED and "run `soh serving link` again" in got["detail"] and (real.sv / ".deploy.link").is_dir()
    monkeypatch.setattr(serving_link.os, "rename", real_rename)
    real.tools.swap = real_swap
    assert serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)["outcome"] == serving_link.LINKED
    assert (real.sv / "deploy.checkout" / ".git").exists() and not (real.sv / ".deploy.link").exists()


@darwin
@pytest.mark.parametrize("dies", ["after the swap", "after the rename"])
def test_a_link_killed_after_the_swap_is_finished_by_running_link_again(real, monkeypatch, dies):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    real_swap, real_repair = real.tools.swap, serving_link._repair

    def swap(a, b):
        real_swap(a, b)
        if dies == "after the swap":
            raise _Killed

    def repair(src, moved):
        raise _Killed
    real.tools.swap = swap
    if dies == "after the rename":
        monkeypatch.setattr(serving_link, "_repair", repair)
    with pytest.raises(_Killed):
        serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    monkeypatch.setattr(serving_link, "_repair", real_repair)
    real.tools.swap = real_swap
    assert (real.sv / "deploy").is_symlink() and not (real.sv / "deploy.checkout" / ".git").exists() == (dies == "after the swap")
    got = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    assert got["outcome"] == serving_link.LINKED, got
    keep = real.sv / "deploy.checkout"
    assert keep.is_dir() and not (real.sv / ".deploy.link").exists() and str(keep) in _g(real.src, "worktree", "list")
    assert _g(keep, "rev-parse", "HEAD") == real.shas[2] and serving_release.report(real.ev)["layout"] == "link"


@darwin
@pytest.mark.parametrize("dies", ["after the swap", "between the unlink and the repair"])
def test_an_undo_killed_part_way_is_finished_by_running_undo_again_and_git_keeps_the_worktree(real, monkeypatch, dies):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    assert serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)["outcome"] == serving_link.LINKED
    real_swap, real_repair = real.tools.swap, serving_link._repair

    def swap(a, b):
        real_swap(a, b)
        raise _Killed

    def repair(src, moved):
        raise _Killed
    if dies == "after the swap":
        real.tools.swap = swap
    else:
        monkeypatch.setattr(serving_link, "_repair", repair)
    with pytest.raises(_Killed):
        serving_link.undo(real.ev, tools=real.tools, steps=real.steps, checks=real.checks)
    monkeypatch.setattr(serving_link, "_repair", real_repair)
    real.tools.swap = real_swap
    assert (real.sv / "deploy" / ".git").exists() and not (real.sv / "deploy").is_symlink()
    refused = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    assert refused["outcome"] == serving_link.REFUSED and "--undo" in refused["detail"]
    got = serving_link.undo(real.ev, tools=real.tools, steps=real.steps, checks=real.checks)
    assert got["outcome"] == serving_link.UNDONE, got
    assert not (real.sv / "deploy.checkout").exists() and not (real.sv / "deploy.checkout").is_symlink()
    _g(real.src, "worktree", "prune")
    assert str(real.sv / "deploy") in _g(real.src, "worktree", "list") and serving_release.report(real.ev)["layout"] == "checkout"


@darwin
@pytest.mark.parametrize("reinstall", [False, True])
def test_a_link_killed_in_its_check_is_not_recorded_as_linked_and_a_rerun_finishes_the_check_and_the_reinstall(real, monkeypatch, reinstall):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    real_verify = serving_link._verify

    def verify(*a, **k):
        raise _Killed
    monkeypatch.setattr(serving_link, "_verify", verify)
    with pytest.raises(_Killed):
        serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools, reinstall=reinstall, clock=lambda: 0.0, sleep=lambda _s: None)
    monkeypatch.setattr(serving_link, "_verify", real_verify)
    assert json.loads((real.sv / serving_link.RECORD).read_text(encoding="utf-8"))["state"] == serving_link.LINKING
    assert (real.sv / "deploy").is_symlink() and not real.lines()
    got = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools, clock=lambda: 0.0, sleep=lambda _s: None)
    assert got["outcome"] == serving_link.LINKED, got
    assert [ln.split(" in ")[0] for ln in real.lines()] == (["install", "audit", "lanes"] if reinstall else ["audit", "lanes"])
    assert json.loads((real.sv / serving_link.RECORD).read_text(encoding="utf-8"))["state"] == serving_link.LINKED
    assert serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)["outcome"] == serving_link.CURRENT


@darwin
def test_link_refuses_while_an_undo_is_open_even_when_the_undo_was_killed_before_the_swap_back(real, monkeypatch):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    assert serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)["outcome"] == serving_link.LINKED
    real_swap = real.tools.swap

    def swap(a, b):
        raise _Killed
    real.tools.swap = swap
    with pytest.raises(_Killed):
        serving_link.undo(real.ev, tools=real.tools, steps=real.steps, checks=real.checks)
    real.tools.swap = real_swap
    assert (real.sv / "deploy").is_symlink()
    got = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    assert got["outcome"] == serving_link.REFUSED and "--undo" in got["detail"] and (real.sv / "deploy").is_symlink()
    assert serving_link.undo(real.ev, tools=real.tools, steps=real.steps, checks=real.checks)["outcome"] == serving_link.UNDONE
    assert (real.sv / "deploy" / ".git").exists() and not (real.sv / "deploy").is_symlink()


@darwin
def test_an_undo_killed_in_its_reinstall_is_not_recorded_as_done_and_a_rerun_of_undo_finishes_the_reinstall(real, monkeypatch):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    monkeypatch.setenv("FAIL", "audit@" + real.rels[2].name)
    real_run, installs = serving_link.deploy_switch.run, []

    def run(cmd, *a, **k):
        if cmd == real.steps.install:
            installs.append(1)
            if len(installs) == 2:
                raise _Killed
        return real_run(cmd, *a, **k)
    monkeypatch.setattr(serving_link.deploy_switch, "run", run)
    with pytest.raises(_Killed):
        serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools, reinstall=True, clock=lambda: 0.0, sleep=lambda _s: None)
    assert json.loads((real.sv / serving_link.RECORD).read_text(encoding="utf-8"))["state"] == serving_link.UNDOING
    assert (real.sv / "deploy" / ".git").exists() and len(installs) == 2
    monkeypatch.setattr(serving_link.deploy_switch, "run", real_run)
    got = serving_link.undo(real.ev, tools=real.tools, steps=real.steps, checks=real.checks)
    assert got["outcome"] == serving_link.UNDONE and "reinstalled" in got["detail"], got
    assert [ln.split(" in ")[0] for ln in real.lines()] == ["install", "audit", "install"]
    assert json.loads((real.sv / serving_link.RECORD).read_text(encoding="utf-8"))["state"] == serving_link.UNDONE


@darwin
def test_a_deploy_that_moved_the_link_before_link_is_run_again_is_not_undone_by_the_rerun(real, monkeypatch):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    real_swap = real.tools.swap

    def swap(a, b):
        real_swap(a, b)
        raise _Killed
    real.tools.swap = swap
    with pytest.raises(_Killed):
        serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    real.tools.swap = real_swap
    _point(real.sv / "deploy", real.rels[1])
    monkeypatch.setenv("FAIL", "audit@" + real.rels[1].name)
    got = serving_link.link(real.ev, checks=real.checks, steps=real.steps, tools=real.tools)
    assert got["outcome"] == serving_link.LINKED and "moved on" in got["detail"], got
    assert (real.sv / "deploy").is_symlink() and (real.sv / "deploy").resolve() == real.rels[1].resolve()
    assert (real.sv / "deploy.checkout" / ".git").exists() and not real.lines()


def test_a_holder_whose_pid_is_another_process_now_does_not_read_as_running_or_stopped(split, monkeypatch):
    with serving_update.exclusive(split.ev):
        rec = json.loads(serving_update._holder_file(split.ev).read_text(encoding="utf-8"))
        assert rec["identity"]["pid"] == os.getpid() and rec["identity"]["started"] == proc_identity.started(os.getpid())
        assert "running" in serving_update.lock_holder(split.ev)
        monkeypatch.setattr(proc_identity, "stopped", lambda pid: pytest.fail("a reused pid is asked whether it is stopped"))
        serving_update._holder_file(split.ev).write_text(json.dumps({**rec, "identity": {**rec["identity"], "started": "Thu Jan  1 00:00:00 1970"}}), encoding="utf-8")
        why = serving_update.lock_holder(split.ev)
        assert "no longer running" in why and "running," not in why.replace("no longer running", "")


def test_a_serving_record_that_never_began_a_move_holds_no_release(split):
    (split.sv / deploy_switch.SERVING_RECORD).write_text(json.dumps({"target": str(split.new), "previous": str(split.old), "stage": "", "outcome": ""}), encoding="utf-8")
    assert serving_release.linked(split.ev) == {split.old.resolve()} and serving_release.previous_of(split.sv) == split.old.resolve()
    (split.sv / deploy_switch.SERVING_RECORD).write_text(json.dumps({"target": str(split.new), "previous": str(split.old), "stage": "flipping", "outcome": ""}), encoding="utf-8")
    assert serving_release.linked(split.ev) == {split.old.resolve(), split.new.resolve()}


@pytest.mark.gauntlet(NS, site="harness/proc_identity.py:stopped:except")
@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="the process table is darwin's and linux's")
def test_a_suspended_process_reads_as_stopped_and_a_resumed_one_does_not():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        time.sleep(0.3)
        assert proc_identity.stopped(child.pid) is False
        os.kill(child.pid, signal.SIGSTOP)
        for _ in range(50):
            if proc_identity.stopped(child.pid):
                break
            time.sleep(0.1)
        assert proc_identity.stopped(child.pid) is True
        os.kill(child.pid, signal.SIGCONT)
        time.sleep(0.3)
        assert proc_identity.stopped(child.pid) is False
    finally:
        child.kill()
        child.wait()
    assert proc_identity.stopped(child.pid) is None
