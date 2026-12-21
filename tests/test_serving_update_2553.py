"""The split serving home follows the eval home's release: pruned never, shown, updated with every refusal read first, rolled back. #2553."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest
from test_deploy_1506 import _Done, _commit, _deploys, _git, _queue, _schema, _worker_runs, alerts, posix, world  # noqa: F401

from harness import deploy, deploy_switch, paths, serving_update, workqueue as wq
from harness import memory_store as ms
from harness.commands import deploy as deploy_cmd

SCHEMA = 112
STEP = """import os, sys
name, here = sys.argv[1], os.path.basename(os.getcwd())
link = os.path.basename(os.path.realpath(os.path.join(os.environ["LOCALHARNESS_HOME"], "deploy")))
env = os.environ
open(env["STEP_LOG"], "a").write(f"{name} in {here} link={link} role={env.get('LH_ROLE')} sweep={env.get('LH_DEPLOY_DURING_SWEEP', '')}\\n")
if f"{name}@{here}" in env.get("HANG", "").split():
    import subprocess, time
    kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    open(env["STEP_LOG"] + ".pid", "w").write(str(kid.pid))
    time.sleep(120)
sys.exit(1 if f"{name}@{here}" in env.get("FAIL", "").split() else 0)
"""


def _release(root: Path, name: str, schema: int = SCHEMA) -> Path:
    d = root / name
    (d / "scripts").mkdir(parents=True)
    (d / "harness" / "memory_store").mkdir(parents=True)
    (d / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
    (d / "scripts" / "launchd.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (d / "harness" / "memory_store" / "schema.py").write_text(f"SCHEMA_VERSION = {schema}\n", encoding="utf-8")
    return d


def _point(link: Path, to: Path) -> None:
    link.unlink(missing_ok=True)
    link.symlink_to(to)


def _plant(tmp_path, monkeypatch):
    """Serving steps that log where they ran and which release the link named, and checks that see nothing wrong."""
    script, log = tmp_path / "step.py", tmp_path / "steps.log"
    script.write_text(STEP, encoding="utf-8")
    monkeypatch.setenv("STEP_LOG", str(log))
    monkeypatch.delenv("FAIL", raising=False)
    monkeypatch.delenv("HANG", raising=False)
    monkeypatch.setattr(serving_update, "POLL_S", 0.0)

    def argv(name):
        return [sys.executable, str(script), name]

    steps = serving_update.Steps(probe=argv("probe"), interactive=argv("interactive"), lan=argv("lan"), nodes=argv("nodes"),
                                 install=argv("install"), audit=argv("audit"), lanes=argv("lanes"), smoke=argv("smoke"),
                                 alert=argv("alert"))
    calls = []

    def seen(name, value):
        def check(*_a):
            calls.append(name)
            return value
        return check

    checks = serving_update.Checks(gate=seen("gate", ""), loops=seen("loops", []), env_problem=seen("env", ""),
                                   schema=seen("schema", SCHEMA), held=seen("held", ""), in_flight=seen("lanes", 0),
                                   deploying=seen("deploying", ""), alive=seen("alive", False))
    return steps, checks, calls, log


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
    steps, checks, calls, log = _plant(tmp_path, monkeypatch)
    return types.SimpleNamespace(ev=ev, sv=sv, root=root, old=old, mid=mid, new=new, steps=steps, checks=checks, calls=calls,
                                 log=log, lines=lambda: log.read_text(encoding="utf-8").splitlines() if log.exists() else [],
                                 serving=lambda: (sv / "deploy").resolve().name)


def PREFLIGHT(release):
    return [f"{name} in {release}" for name in ("probe", "interactive", "lan", "nodes")]


def _steps_of(split) -> list[str]:
    return [ln.split(" link=")[0] for ln in split.lines()]


def test_prune_keeps_the_release_the_serving_link_names_though_nothing_runs_from_it(split, monkeypatch):
    monkeypatch.setattr(deploy, "KEEP_RELEASES", 2)
    _release(split.root, "8-ddd")
    _point(split.ev / "deploy", split.root / "8-ddd")
    gone = deploy.prune({split.root / "8-ddd"}, split.root / "8-ddd", room=1, holding=lambda drop: {p: [] for p in drop})
    assert (split.root / "5-aaa").is_dir() and "5-aaa" not in gone
    assert sorted(p.name for p in split.root.iterdir()) == ["5-aaa", "8-ddd"]


def test_prune_is_unchanged_on_a_machine_without_a_serving_home(split, monkeypatch):
    monkeypatch.setattr(deploy, "KEEP_RELEASES", 2)
    (split.sv / "role").unlink()
    deploy.prune({split.new}, split.new, room=1, holding=lambda drop: {p: [] for p in drop})
    assert sorted(p.name for p in split.root.iterdir()) == ["7-bbb"]


def test_the_report_names_the_serving_release_and_how_many_releases_it_is_behind(split):
    rep = serving_update.report(split.ev)
    assert (Path(rep["release"]).name, Path(rep["live"]).name, rep["behind"], rep["current"]) == ("5-aaa", "7-bbb", 2, False)
    said = serving_update.line(rep)
    assert "5-aaa" in said and "2 release(s) behind" in said and "7-bbb" in said and "soh deploy serving-update" in said
    _point(split.sv / "deploy", split.new)
    assert serving_update.report(split.ev)["current"] and "the release the eval home serves" in serving_update.line(
        serving_update.report(split.ev))


def test_the_report_is_none_without_a_serving_home(split):
    (split.sv / "role").write_text("scheduler\n", encoding="utf-8")
    assert serving_update.report(split.ev) is None


@pytest.mark.sqlite_store
def test_deploy_status_carries_the_serving_homes_release(split):
    with wq._store() as c:
        got = deploy.status(c)
    assert Path(got["serving_home"]["release"]).name == "5-aaa" and got["serving_home"]["behind"] == 2


def test_an_update_checks_every_refusal_first_then_moves_the_link_reinstalls_and_verifies(split, monkeypatch):
    monkeypatch.setenv("LH_DEPLOY_DURING_SWEEP", "1")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.UPDATED and split.serving() == "7-bbb"
    assert split.calls[:7] == ["deploying", "gate", "env", "loops", "schema", "lanes", "held"]
    assert _steps_of(split) == [*PREFLIGHT("7-bbb"), *PREFLIGHT("5-aaa"), "install in 7-bbb", "audit in 7-bbb", "lanes in 7-bbb",
                                "smoke in 7-bbb"]
    assert all(" link=5-aaa " in ln for ln in split.lines()[:8]) and all(" link=7-bbb " in ln for ln in split.lines()[8:])
    assert all("role=serving sweep=" in ln and not ln.endswith("sweep=1") for ln in split.lines())
    assert json.loads((split.sv / serving_update.RECORD).read_text(encoding="utf-8"))["outcome"] == serving_update.UPDATED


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
    "discover loop": lambda s: setattr(s.checks, "loops", lambda _h: [{"what": "discover loop", "pid": 4, "started": 0,
                                                                      "commit": ""}]),
    "deploy switching": lambda s: setattr(s.checks, "deploying", lambda: "deploy 9 is switching the eval home"),
    "store ahead": lambda s: setattr(s.checks, "schema", lambda: SCHEMA + 1),
    "store unreadable": lambda s: setattr(s.checks, "schema", lambda: None),
    "previous release pruned": lambda s: [p.unlink() for p in (s.old / "scripts").iterdir()],
    "target unbuilt": lambda s: (s.new / "scripts" / "launchd.sh").unlink(),
    "eval link outside releases": lambda s: _point(s.ev / "deploy", s.sv),
    "another update running": lambda s: (serving_update._save(s.sv, {"pid": 4242, "outcome": "", "target": "x"}),
                                          setattr(s.checks, "alive", lambda _p: True)),
}


@pytest.mark.parametrize("why", REFUSALS)
def test_a_refusal_the_reinstall_or_its_rollback_would_meet_stops_the_update_before_anything_moves(split, why):
    REFUSALS[why](split)
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.REFUSED, got
    assert split.lines() == [] and split.serving() == "5-aaa"
    assert not (split.sv / serving_update.RECORD).exists() or not json.loads(
        (split.sv / serving_update.RECORD).read_text(encoding="utf-8")).get("stage")


def test_a_probe_the_rollbacks_release_would_fail_refuses_before_the_link_moves(split, monkeypatch):
    monkeypatch.setenv("FAIL", "probe@5-aaa")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.REFUSED and "nothing was stopped" in got["detail"]
    assert _steps_of(split) == [*PREFLIGHT("7-bbb"), "probe in 5-aaa"] and split.serving() == "5-aaa"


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
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks, clock=lambda: float(next(clock)),
                                sleep=lambda _s: None)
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
    ran = _steps_of(split)
    assert ran[-4:] == ["install in 5-aaa", "audit in 5-aaa", "smoke in 5-aaa", "alert in 5-aaa"], ran
    assert "link=5-aaa" in split.lines()[-4] and "install in 7-bbb" in ran
    assert json.loads((split.sv / serving_update.RECORD).read_text(encoding="utf-8"))["outcome"] == serving_update.ROLLED_BACK


def test_a_rollback_that_fails_too_says_the_serving_home_is_broken(split, monkeypatch):
    monkeypatch.setenv("FAIL", "smoke@7-bbb install@5-aaa")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.BROKEN and "rollback to 5-aaa failed too" in got["detail"]
    assert _steps_of(split)[-1] == "alert in 5-aaa"


def test_a_previous_release_that_cannot_read_the_store_is_not_put_back(split, monkeypatch):
    (split.old / "harness" / "memory_store" / "schema.py").write_text(f"SCHEMA_VERSION = {SCHEMA - 1}\n", encoding="utf-8")
    monkeypatch.setenv("FAIL", "smoke@7-bbb")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.KEPT and split.serving() == "7-bbb"
    assert "install in 5-aaa" not in _steps_of(split) and "cannot read the store" in got["detail"]


def test_the_environment_drops_the_sweep_override_and_names_the_serving_role(split, monkeypatch):
    monkeypatch.setenv("LH_DEPLOY_DURING_SWEEP", "1")
    monkeypatch.setenv("LH_DEPLOY", "/elsewhere")
    got = serving_update.env(split.ev, split.sv)
    assert "LH_DEPLOY_DURING_SWEEP" not in got and "LH_DEPLOY" not in got
    assert (got["LH_ROLE"], got[paths.ENV_VAR], got[paths.EVAL_HOME_ENV]) == ("serving", str(split.sv), str(split.ev))


def test_a_migrating_deploy_the_serving_release_cannot_read_is_refused_and_names_the_command(split):
    got = serving_update.schema_problem(SCHEMA, SCHEMA + 1, split.ev, "abc123")
    assert "speaks 112" in got and "soh deploy now abc123 --with-serving" in got
    assert serving_update.schema_problem(SCHEMA, SCHEMA, split.ev) == ""
    (split.sv / "role").unlink()
    assert serving_update.schema_problem(SCHEMA, SCHEMA + 1, split.ev) == ""


def test_an_update_that_was_kept_or_broken_runs_again_though_the_link_is_on_the_target(split):
    _point(split.sv / "deploy", split.new)
    for outcome in (serving_update.KEPT, serving_update.BROKEN):
        serving_update._save(split.sv, {"outcome": outcome, "target": str(split.new)})
        assert not serving_update.plan(split.ev, split.checks).current
    serving_update._save(split.sv, {"outcome": serving_update.UPDATED, "target": str(split.new)})
    assert serving_update.plan(split.ev, split.checks).current


def test_the_pre_switch_plan_reads_the_release_a_deploy_built_and_not_the_schema_or_a_switch_in_progress(split):
    built = _release(split.root, "8-ddd", SCHEMA + 1)
    split.checks.deploying = lambda: "deploy 9 is switching the eval home"
    split.checks.schema = lambda: SCHEMA
    assert serving_update.plan(split.ev, split.checks, target=built).why == []
    split.checks.env_problem = lambda _p: "no recorded install environment"
    assert "no recorded install environment" in serving_update.plan(split.ev, split.checks, target=built).why
    (built / "scripts" / "launchd.sh").unlink()
    assert any("not built" in w for w in serving_update.plan(split.ev, split.checks, target=built).why)


def test_the_update_after_a_deploy_is_off():
    assert serving_update.AFTER_DEPLOY == 0


@pytest.mark.sqlite_store
@posix
def test_a_deploy_that_migrates_refuses_before_the_switch_when_the_serving_release_cannot_read_the_new_schema(world):
    sv = paths.home().with_name(paths.home().name + "-serving")
    sv.mkdir()
    (sv / "role").write_text("serving\n", encoding="utf-8")
    _point(sv / "deploy", _release(paths.home() / "releases", "5-aaa", ms.SCHEMA_VERSION))
    job = _queue(world, {"harness/memory_store/schema.py": f"SCHEMA_VERSION = {ms.SCHEMA_VERSION + 1}\n"})
    ran = _worker_runs(job, world)
    d = _deploys()[0]
    assert ran["state"] == wq.FAILED and d["outcome"] == deploy.FAILED and "serving home's release 5-aaa" in d["detail"]
    assert d["backup"] == "" and _schema() == ms.SCHEMA_VERSION
    assert _git(world["link"], "rev-parse", "HEAD") == world["first"]
    assert "reinstall" not in world["log"].read_text(encoding="utf-8") and not wq.paused()


@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("on, want", [(0, []), (1, [*deploy.SOH, "deploy", "serving-update"])])
def test_a_deploy_records_the_serving_update_for_its_switch_only_when_the_knob_is_on(world, tmp_path, monkeypatch, on, want):
    _serving_world(world, tmp_path, monkeypatch)
    monkeypatch.setattr(serving_update, "AFTER_DEPLOY", on)
    job = _queue(world, {"f": "two\n"})
    _worker_runs(job, world, spawn=lambda path, release: "held")
    assert deploy._read(deploy.record_path(_deploys()[0]["id"]))["serving_update"] == want


def test_a_failed_serving_update_after_a_deploy_alerts_and_leaves_the_deploy_deployed(tmp_path):
    marks = tmp_path / "marks"
    rec = {"serving_update": [sys.executable, "-c", "import sys; sys.exit(3)"], "release": str(tmp_path), "sha": "a" * 40,
           "alert": [sys.executable, "-c", f"import os; open({str(marks)!r}, 'w').write(os.environ['MONIT_DESCRIPTION'])"],
           "previous": str(tmp_path), "outcome": deploy_switch.DEPLOYED, "stage": deploy_switch.DEPLOYED}
    with open(tmp_path / "log", "w", encoding="utf-8") as log:
        deploy_switch._serving(rec, log)
        deploy_switch._serving({**rec, "serving_update": []}, log)
    assert "the serving home was not updated" in marks.read_text(encoding="utf-8") and rec["outcome"] == deploy_switch.DEPLOYED


def test_the_command_runs_the_update_and_exits_one_when_it_did_not_finish(monkeypatch):
    from harness import cli
    assert cli.build_parser().parse_args(["deploy", "serving-update"]).action == "serving-update"
    for outcome, rc in ((serving_update.UPDATED, 0), (serving_update.CURRENT, 0), (serving_update.REFUSED, 1),
                        (serving_update.ROLLED_BACK, 1), (serving_update.BROKEN, 1)):
        monkeypatch.setattr(serving_update, "update", lambda o=outcome: {"outcome": o, "detail": "d"})
        assert deploy_cmd.cmd_deploy(types.SimpleNamespace(action="serving-update", sha="")) == rc


# --- the one-time way through: soh deploy now SHA --with-serving ------------------------------------------------


def _serving_world(world, tmp_path, monkeypatch):
    """A serving home on a release that speaks the store's current schema, and the world's deploy steps carrying the serving ones."""
    steps, checks, calls, log = _plant(tmp_path, monkeypatch)
    sv = paths.home().with_name(paths.home().name + "-serving")
    sv.mkdir()
    (sv / "role").write_text("serving\n", encoding="utf-8")
    _point(sv / "deploy", _release(paths.home() / "releases", "5-aaa", ms.SCHEMA_VERSION))
    world["steps"].serving_steps, world["steps"].serving_checks = steps, checks
    return types.SimpleNamespace(sv=sv, steps=steps, checks=checks, calls=calls, log=log)


def _runs(job, world, spawn):
    """What the worker does with a claimed deploy job: run its command here, as the queue's worker settles it."""
    def popen(argv, cwd=None, stdout=None, stderr=None, env=None):
        at = len(argv) - 1 - argv[::-1].index("run")
        return _Done(deploy.run(argv[at + 1], job["id"], link=world["link"], steps=world["steps"], spawn=spawn,
                                with_serving="--with-serving" in argv))
    return wq.run_one(job, popen=popen)


def _marking(marks):
    """A spawn that runs the switch inline with the serving update replaced by a mark, so no real command runs."""
    def spawn(path, release):
        rec = deploy_switch.load(path)
        mark = ("import os; open(%r, 'a').write(('paused ' if os.path.exists(%r) else 'free ') + os.environ.get(%r, '') + '\\n')"
                % (str(marks), rec["queue_flag"], deploy_switch.SERVING_FOR_ENV))
        rec["serving_update"] = [] if not rec["serving_update"] else [sys.executable, "-c", mark]
        rec["serving_update_was"] = deploy_switch.load(path)["serving_update"]
        deploy_switch.save(path, rec)
        deploy_switch.switch(path)
        return "inline"
    return spawn


def _newest_job(sha):
    return [j for j in wq.jobs() if j["kind"] == deploy.KIND and j["output"] == sha][-1]


@pytest.mark.sqlite_store
@posix
def test_a_migrating_release_deadlocks_without_the_flag_and_deploys_with_it_and_the_flag_does_not_stay(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    marks = tmp_path / "marks"
    # The test's own code speaks the old schema and would refuse a store a real migration moved ahead.
    world["steps"].migrate = ["true"]
    job = _queue(world, {"harness/memory_store/schema.py": f"SCHEMA_VERSION = {ms.SCHEMA_VERSION + 1}\n"})
    sha = job["output"]
    # Neither command goes first: the deploy refuses on the serving schema, and the update refuses the release as the store is behind it.
    _runs(job, world, _marking(marks))
    d = _deploys()[0]
    assert d["outcome"] == deploy.FAILED and f"soh deploy now {sha} --with-serving" in d["detail"] and _schema() == ms.SCHEMA_VERSION
    built = next(p for p in deploy.releases_dir().iterdir() if p.name.endswith(sha[:12]))
    live = world["link"].resolve()
    _point(world["link"], built)
    sw.checks.schema = lambda: ms.SCHEMA_VERSION
    stuck = serving_update.update(paths.home(), steps=sw.steps, checks=sw.checks)
    _point(world["link"], live)
    assert stuck["outcome"] == serving_update.REFUSED and "speaks schema" in stuck["detail"]
    # The flagged deploy goes through and updates the serving home straight after the switch.
    again = deploy.poll(src=world["link"], sha=sha, force=True, green=_green_sha, environ={}, with_serving=True)["queued"]
    assert again["argv"][-1] == "--with-serving"
    _runs(again, world, _marking(marks))
    assert [x["outcome"] for x in wq.settle_deploys()] == [deploy.DEPLOYED]
    done = _deploys()[0]
    assert (done["schema_to"], Path(done["backup"]).is_file()) == (ms.SCHEMA_VERSION + 1, True)
    assert marks.read_text(encoding="utf-8") == f"paused {done['id']}\n"
    assert deploy._read(deploy.record_path(_deploys()[0]["id"]))["serving_update_was"][-2:] == ["deploy", "serving-update"]


def _green_sha(sha):
    return True, f"local-gate passed for {sha[:12]}"


@pytest.mark.sqlite_store
@posix
def test_an_unflagged_refusal_alerts_once_per_sha_and_the_poll_does_not_retry_it(world, tmp_path, monkeypatch):
    _serving_world(world, tmp_path, monkeypatch)
    job = _queue(world, {"harness/memory_store/schema.py": f"SCHEMA_VERSION = {ms.SCHEMA_VERSION + 1}\n"})
    sha = job["output"]
    _runs(job, world, _marking(tmp_path / "marks"))
    again = deploy.poll(src=world["link"], sha=sha, force=True, green=_green_sha, environ={})["queued"]
    _runs(again, world, _marking(tmp_path / "marks"))
    assert world["log"].read_text(encoding="utf-8").count("alert deploy of") == 1
    got = deploy.poll(src=world["link"], sha=sha, green=_green_sha, environ={})
    assert got["queued"] is None and "not retried" in got["why"] and "--with-serving" in got["why"]
    assert deploy.poll(src=world["link"], sha=sha, force=True, green=_green_sha, environ={})["queued"]


@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("known", ["install env", "probe of the serving release", "gate"])
def test_a_serving_refusal_known_before_the_switch_stops_the_flagged_deploy_with_nothing_changed(world, tmp_path, monkeypatch, known):
    sw = _serving_world(world, tmp_path, monkeypatch)
    if known == "install env":
        sw.checks.env_problem = lambda _p: "no recorded install environment"
    elif known == "gate":
        sw.checks.gate = lambda _h: "the live gate refuses"
    else:
        monkeypatch.setenv("FAIL", "probe@5-aaa")
    _commit(world["work"], {"harness/memory_store/schema.py": f"SCHEMA_VERSION = {ms.SCHEMA_VERSION + 1}\n"}, "next")
    flagged = deploy.poll(src=world["link"], green=_green_sha, environ={}, with_serving=True)["queued"]
    ran = _runs(flagged, world, _marking(tmp_path / "marks"))
    d = _deploys()[0]
    assert ran["state"] == wq.FAILED and d["outcome"] == deploy.FAILED and "serving update after this deploy would be refused" in d["detail"]
    assert d["backup"] == "" and _schema() == ms.SCHEMA_VERSION
    assert _git(world["link"], "rev-parse", "HEAD") == world["first"]
    assert "reinstall" not in world["log"].read_text(encoding="utf-8") and not wq.paused()
    assert not (tmp_path / "marks").exists()


def test_the_flag_goes_with_now_and_run_only(monkeypatch):
    from harness import cli
    args = cli.build_parser().parse_args(["deploy", "poll", "--with-serving"])
    assert deploy_cmd.cmd_deploy(args) == 1


@pytest.mark.sqlite_store
@posix
def test_the_flag_belongs_to_its_one_deploy_and_the_next_one_records_no_serving_update(world, tmp_path, monkeypatch):
    _serving_world(world, tmp_path, monkeypatch)
    _commit(world["work"], {"f": "one\n"}, "one")
    flagged = deploy.poll(src=world["link"], green=_green_sha, environ={}, with_serving=True)["queued"]
    assert flagged["argv"][-1] == "--with-serving"
    _runs(flagged, world, lambda path, release: "held")
    plain = _queue(world, {"f": "two\n"})
    assert "--with-serving" not in plain["argv"]
    _runs(plain, world, lambda path, release: "held")
    by_sha = {d["sha"]: deploy._read(deploy.record_path(d["id"])) for d in _deploys()}
    assert by_sha[flagged["output"]]["serving_update"][-2:] == ["deploy", "serving-update"]
    assert by_sha[plain["output"]]["serving_update"] == []


# --- review findings: idle before migrating, one lock, the rollback target, killed steps, re-runs, no home, preflight, the queue ---


def _hooked(monkeypatch, name, where, hook):
    """Run `hook` as the update's `name` step begins in release `where`: the interleaving, inside the update."""
    real = serving_update._step

    def step(argv, cwd, *a, **k):
        if argv[-1] == name and Path(cwd).name == where:
            hook()
        return real(argv, cwd, *a, **k)
    monkeypatch.setattr(serving_update, "_step", step)


def _holder(tmp_path, eval_home):
    """A separate process holding the serving update lock, as a manual update would."""
    code = ("import fcntl, sys, time\nf = open(sys.argv[1], 'a')\nfcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "print('held', flush=True)\ntime.sleep(300)\n")
    child = subprocess.Popen([sys.executable, "-c", code, str(Path(eval_home) / serving_update.LOCK)], stdout=subprocess.PIPE, text=True)
    assert child.stdout.readline().strip() == "held"
    return child


@pytest.mark.sqlite_store
@posix
def test_f1_a_flagged_deploy_waits_for_idle_lanes_before_it_migrates_and_stops_with_nothing_changed(world, tmp_path, monkeypatch):
    sw = _serving_world(world, tmp_path, monkeypatch)
    sw.checks.in_flight = lambda: 3
    monkeypatch.setattr(serving_update, "IDLE_WAIT_S", 0.0)
    _commit(world["work"], {"harness/memory_store/schema.py": f"SCHEMA_VERSION = {ms.SCHEMA_VERSION + 1}\n"}, "next")
    job = deploy.poll(src=world["link"], green=_green_sha, environ={}, with_serving=True)["queued"]
    assert _runs(job, world, _marking(tmp_path / "marks"))["state"] == wq.FAILED
    d = _deploys()[0]
    assert d["outcome"] == deploy.FAILED and "not idle" in d["detail"] and "nothing was changed" in d["detail"]
    assert d["backup"] == "" and _schema() == ms.SCHEMA_VERSION and not wq.paused()
    assert _git(world["link"], "rev-parse", "HEAD") == world["first"]


def test_f1_after_the_store_migrated_the_update_goes_on_past_a_busy_gateway(split, monkeypatch):
    monkeypatch.setenv(deploy_switch.SERVING_FOR_ENV, "9")
    monkeypatch.setattr(serving_update, "IDLE_WAIT_S", 0.0)
    split.checks.in_flight = lambda: 5
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks, sleep=lambda _s: None)
    assert got["outcome"] == serving_update.UPDATED and split.serving() == "7-bbb"


def test_f1_after_the_store_migrated_a_refusal_is_recorded_and_alerted_not_left_silent(split, monkeypatch):
    monkeypatch.setenv(deploy_switch.SERVING_FOR_ENV, "9")
    split.checks.env_problem = lambda _p: "no recorded install environment"
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    rec = json.loads((split.sv / serving_update.RECORD).read_text(encoding="utf-8"))
    assert got["outcome"] == serving_update.REFUSED and "already migrated" in got["detail"] and rec["outcome"] == serving_update.REFUSED
    assert _steps_of(split) == ["alert in 5-aaa"] and split.serving() == "5-aaa"


def test_f2_a_second_update_started_while_one_is_between_its_flip_and_its_verify_is_refused_and_moves_nothing(split, monkeypatch):
    seen = []
    _hooked(monkeypatch, "install", "7-bbb", lambda: seen.append(serving_update.update(split.ev, steps=split.steps, checks=split.checks)))
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.UPDATED
    assert [x["outcome"] for x in seen] == [serving_update.REFUSED] and "another serving update" in seen[0]["detail"]
    assert _steps_of(split).count("install in 7-bbb") == 1


@pytest.mark.sqlite_store
@posix
def test_f2_a_deploy_that_starts_while_a_serving_update_holds_the_lock_stops_before_it_changes_anything(world, tmp_path, monkeypatch):
    _serving_world(world, tmp_path, monkeypatch)
    monkeypatch.setattr(serving_update, "IDLE_WAIT_S", 0.0)
    holder = _holder(tmp_path, paths.home())
    try:
        job = _queue(world, {"f": "two\n"})
        spawned = []
        _runs(job, world, lambda path, release: spawned.append(path) or "held")
    finally:
        holder.kill()
        holder.wait()
    d = _deploys()[0]
    assert spawned == [] and d["outcome"] == deploy.FAILED and "serving update is running" in d["detail"] and not wq.paused()
    assert _git(world["link"], "rev-parse", "HEAD") == world["first"]


def test_f3_prune_in_another_deploy_keeps_the_rollback_target_while_the_update_is_open(split, monkeypatch):
    monkeypatch.setattr(deploy, "KEEP_RELEASES", 2)
    _hooked(monkeypatch, "install", "7-bbb", lambda: deploy.prune({split.new}, split.new, room=1,
                                                                   holding=lambda drop: {p: [] for p in drop}))
    monkeypatch.setenv("FAIL", "install@7-bbb")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.ROLLED_BACK and split.serving() == "5-aaa"
    assert "install in 5-aaa" in _steps_of(split) and not (split.root / "6-ccc").exists()


def test_f4_a_step_that_outlives_its_timeout_is_killed_with_what_it_started(split, monkeypatch):
    monkeypatch.setattr(deploy_switch, "INSTALL_TIMEOUT_S", 1.0)
    monkeypatch.setenv("HANG", "install@7-bbb")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.ROLLED_BACK and "timed out" in got["detail"]
    kid = int(Path(str(split.log) + ".pid").read_text(encoding="utf-8"))
    for _ in range(50):
        try:
            os.kill(kid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    with pytest.raises(ProcessLookupError):
        os.kill(kid, 0)


def test_f4_the_switch_gives_the_update_its_own_budget_not_the_switch_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(deploy_switch, "SWITCH_DEADLINE_S", 1.0)
    marks = tmp_path / "marks"
    rec = {"serving_update": [sys.executable, "-c", f"import time; time.sleep(2); open({str(marks)!r}, 'w').write('done')"],
           "serving_update_budget": 30.0, "release": str(tmp_path), "sha": "a" * 40, "id": 3,
           "alert": [sys.executable, "-c", ""], "previous": str(tmp_path), "outcome": deploy_switch.DEPLOYED}
    with open(tmp_path / "log", "w", encoding="utf-8") as log:
        deploy_switch._serving(rec, log)
    assert marks.read_text(encoding="utf-8") == "done"


def test_f4_an_exception_after_the_flip_still_rolls_back_and_a_signal_is_recorded_and_alerted(split, monkeypatch):
    real = serving_update._install
    calls = []

    def boom(steps, release, log, environ):
        calls.append(release.name)
        if release.name == "7-bbb":
            raise RuntimeError("disk gone")
        return real(steps, release, log, environ)
    monkeypatch.setattr(serving_update, "_install", boom)
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.ROLLED_BACK and "RuntimeError: disk gone" in got["detail"] and split.serving() == "5-aaa"

    _point(split.sv / "deploy", split.old)

    def stop(steps, release, log, environ):
        raise KeyboardInterrupt()
    monkeypatch.setattr(serving_update, "_install", stop)
    with pytest.raises(KeyboardInterrupt):
        serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    rec = json.loads((split.sv / serving_update.RECORD).read_text(encoding="utf-8"))
    assert rec["outcome"] == "" and "interrupted" in rec["stage"] and _steps_of(split)[-1] == "alert in 5-aaa"


def test_f5_a_rerun_after_kept_keeps_the_original_previous_release_and_never_reports_a_rollback_that_changed_nothing(split, monkeypatch):
    (split.old / "harness" / "memory_store" / "schema.py").write_text(f"SCHEMA_VERSION = {SCHEMA - 1}\n", encoding="utf-8")
    monkeypatch.setenv("FAIL", "smoke@7-bbb")
    first = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    again = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert (first["outcome"], again["outcome"]) == (serving_update.KEPT, serving_update.KEPT) and split.serving() == "7-bbb"
    rec = json.loads((split.sv / serving_update.RECORD).read_text(encoding="utf-8"))
    assert Path(rec["previous"]).name == "5-aaa" and "install in 5-aaa" not in _steps_of(split)
    monkeypatch.delenv("FAIL")
    done = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert done["outcome"] == serving_update.UPDATED


def test_f5_a_rerun_after_broken_goes_forward_and_a_pid_another_process_now_holds_is_not_a_running_update(split, tmp_path):
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        ident = {**proc_identity_of(sleeper.pid), "started": "a start time it never had"}
        serving_update._save(split.sv, {"pid": sleeper.pid, "identity": ident, "outcome": "", "target": str(split.new),
                                        "previous": str(split.old), "started": time.time()})
        split.checks.alive = lambda _p: True
        assert serving_update.plan(split.ev, split.checks).why == []
        serving_update._save(split.sv, {"pid": sleeper.pid, "identity": proc_identity_of(sleeper.pid), "outcome": "",
                                        "target": str(split.new), "previous": str(split.old), "started": time.time()})
        assert any("is running" in w for w in serving_update.plan(split.ev, split.checks).why)
    finally:
        sleeper.kill()
        sleeper.wait()


def proc_identity_of(pid):
    from harness import proc_identity
    return proc_identity.identity(pid)


@pytest.mark.sqlite_store
@posix
@pytest.mark.parametrize("knob", [0, 1])
def test_f6_a_machine_with_no_serving_home_deploys_on_flag_or_knob_and_records_no_update(world, monkeypatch, knob):
    monkeypatch.setattr(serving_update, "AFTER_DEPLOY", knob)
    _commit(world["work"], {"f": "one\n"}, "one")
    job = deploy.poll(src=world["link"], green=_green_sha, environ={}, with_serving=True)["queued"]
    _runs(job, world, lambda path, release: "held")
    d = _deploys()[0]
    assert d["outcome"] != deploy.FAILED and deploy._read(deploy.record_path(d["id"]))["serving_update"] == []


def test_f6_the_command_with_no_serving_home_says_there_is_nothing_to_update_and_succeeds(split):
    (split.sv / "role").unlink()
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.NONE and got["outcome"] in serving_update.OK and split.lines() == []
    with open(split.log, "a", encoding="utf-8") as log:
        assert serving_update.deploy_problem(split.new, split.ev, log, split.steps, split.checks) == ""


@pytest.mark.parametrize("name, release", [("interactive", "7-bbb"), ("lan", "7-bbb"), ("nodes", "7-bbb"),
                                           ("interactive", "5-aaa"), ("lan", "5-aaa"), ("nodes", "5-aaa")])
def test_f7_a_check_reinstall_ends_on_is_read_from_both_releases_before_anything_stops(split, monkeypatch, name, release):
    monkeypatch.setenv("FAIL", f"{name}@{release}")
    got = serving_update.update(split.ev, steps=split.steps, checks=split.checks)
    assert got["outcome"] == serving_update.REFUSED and "nothing was stopped" in got["detail"] and split.serving() == "5-aaa"
    assert not any(ln.startswith(("install", "audit", "smoke", "lanes")) for ln in _steps_of(split))
    assert _steps_of(split)[-1] == f"{name} in {release}"


@pytest.mark.sqlite_store
@posix
def test_f8_a_refused_newest_commit_does_not_hide_an_older_green_one(world, tmp_path, monkeypatch):
    _serving_world(world, tmp_path, monkeypatch)
    older = _commit(world["work"], {"f": "older\n"}, "older")
    newer = _commit(world["work"], {"harness/memory_store/schema.py": f"SCHEMA_VERSION = {ms.SCHEMA_VERSION + 1}\n"}, "newer")
    first = deploy.poll(src=world["link"], green=_green_sha, environ={})["queued"]
    assert first["output"] == newer
    _runs(first, world, lambda path, release: "held")
    got = deploy.poll(src=world["link"], green=_green_sha, environ={})
    assert got["queued"] is not None and got["queued"]["output"] == older


@pytest.mark.sqlite_store
@posix
def test_f8_the_flag_on_a_deploy_already_queued_upgrades_it_while_pending_and_says_so_once_it_started(world):
    job = _queue(world, {"f": "two\n"})
    got = deploy.poll(src=world["link"], sha=job["output"], force=True, green=_green_sha, environ={}, with_serving=True)
    assert got["upgraded"] and got["queued"]["id"] == job["id"] and got["queued"]["argv"][-1] == "--with-serving"
    assert [j["id"] for j in wq.jobs() if j["kind"] == deploy.KIND] == [job["id"]]
    wq._claim(wq.get(job["id"]), wq.log_dir() / f"{job['id']}.log")
    plain = _queue(world, {"f": "three\n"})
    wq._claim(wq.get(plain["id"]), wq.log_dir() / f"{plain['id']}.log")
    late = deploy.poll(src=world["link"], sha=plain["output"], force=True, green=_green_sha, environ={}, with_serving=True)
    assert late["queued"] is None and "--with-serving was not applied" in late["why"]


def test_f1_the_update_a_switch_runs_does_not_take_its_own_deploy_for_another_one_switching(monkeypatch):
    monkeypatch.setattr(deploy, "activity", lambda now: {"id": 9, "running": True})
    monkeypatch.delenv(deploy_switch.SERVING_FOR_ENV, raising=False)
    assert "deploy 9 is switching" in serving_update._deploying()
    monkeypatch.setenv(deploy_switch.SERVING_FOR_ENV, "9")
    assert serving_update._deploying() == ""
    monkeypatch.setenv(deploy_switch.SERVING_FOR_ENV, "8")
    assert "deploy 9 is switching" in serving_update._deploying()
