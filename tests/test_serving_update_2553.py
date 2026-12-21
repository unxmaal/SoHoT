"""The split serving home follows the eval home's release: pruned never, shown, updated with every refusal read first, rolled back. #2553."""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest
from test_deploy_1506 import _deploys, _git, _queue, _schema, _worker_runs, alerts, posix, world  # noqa: F401

from harness import deploy, deploy_switch, paths, serving_update, workqueue as wq
from harness import memory_store as ms
from harness.commands import deploy as deploy_cmd

SCHEMA = 112
STEP = """import os, sys
name, here = sys.argv[1], os.path.basename(os.getcwd())
link = os.path.basename(os.path.realpath(os.path.join(os.environ["LOCALHARNESS_HOME"], "deploy")))
env = os.environ
open(env["STEP_LOG"], "a").write(f"{name} in {here} link={link} role={env.get('LH_ROLE')} sweep={env.get('LH_DEPLOY_DURING_SWEEP', '')}\\n")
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
    script, log = tmp_path / "step.py", tmp_path / "steps.log"
    script.write_text(STEP, encoding="utf-8")
    monkeypatch.setenv("STEP_LOG", str(log))
    monkeypatch.delenv("FAIL", raising=False)
    monkeypatch.setattr(serving_update, "POLL_S", 0.0)

    def argv(name):
        return [sys.executable, str(script), name]

    steps = serving_update.Steps(probe=argv("probe"), install=argv("install"), audit=argv("audit"),
                                 lanes=argv("lanes"), smoke=argv("smoke"), alert=argv("alert"))
    calls = []

    def seen(name, value):
        def check(*_a):
            calls.append(name)
            return value
        return check

    checks = serving_update.Checks(gate=seen("gate", ""), loops=seen("loops", []), env_problem=seen("env", ""),
                                   schema=seen("schema", SCHEMA), held=seen("held", ""), in_flight=seen("lanes", 0),
                                   deploying=seen("deploying", ""), alive=seen("alive", False))
    return types.SimpleNamespace(ev=ev, sv=sv, root=root, old=old, mid=mid, new=new, steps=steps, checks=checks, calls=calls,
                                 log=log, lines=lambda: log.read_text(encoding="utf-8").splitlines() if log.exists() else [],
                                 serving=lambda: (sv / "deploy").resolve().name)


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
    assert _steps_of(split) == ["probe in 7-bbb", "probe in 5-aaa", "install in 7-bbb", "audit in 7-bbb", "lanes in 7-bbb",
                                "smoke in 7-bbb"]
    assert all(" link=5-aaa " in ln for ln in split.lines()[:2]) and all(" link=7-bbb " in ln for ln in split.lines()[2:])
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
    assert _steps_of(split) == ["probe in 7-bbb", "probe in 5-aaa"] and split.serving() == "5-aaa"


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


def test_a_migrating_deploy_the_serving_release_cannot_read_is_refused_unless_the_update_follows_it(split, monkeypatch):
    (split.old / "harness" / "memory_store" / "schema.py").write_text(f"SCHEMA_VERSION = {SCHEMA}\n", encoding="utf-8")
    assert "speaks 112" in serving_update.schema_problem(SCHEMA, SCHEMA + 1, split.ev)
    assert serving_update.schema_problem(SCHEMA, SCHEMA, split.ev) == ""
    (split.sv / "role").unlink()
    assert serving_update.schema_problem(SCHEMA, SCHEMA + 1, split.ev) == ""
    (split.sv / "role").write_text("serving\n", encoding="utf-8")
    monkeypatch.setattr(serving_update, "AFTER_DEPLOY", 1)
    assert serving_update.schema_problem(SCHEMA, SCHEMA + 1, split.ev) == ""


def test_the_update_after_a_deploy_is_off(split):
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
def test_a_deploy_records_the_serving_update_for_its_switch_only_when_the_knob_is_on(world, monkeypatch, on, want):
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
