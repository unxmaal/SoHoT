"""The serving home's interactive server owns the plan it writes in the eval home; a scratch eval home still only reads it. #2539, #2322."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import shells

from harness import capacity, interactive, paths, store
from tests import conftest
from tests.test_serving_shared_2418 import SHARED, homes  # noqa: F401  (the fixture)

PLAN = {"url": "http://127.0.0.1:18083", "bytes": 1, "lanes": {"code": {"stem": "S", "bytes": 1}}, "skipped": {}}


def _serving(homes, monkeypatch):  # noqa: F811
    eval_home, serving = homes
    monkeypatch.setenv(paths.SHARED_ENV, SHARED)
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    monkeypatch.setenv(paths.ENV_VAR, str(serving))
    return eval_home, serving


def test_the_serving_home_s_interactive_main_writes_the_plan_the_eval_home_reads(homes, monkeypatch):  # noqa: F811
    eval_home, serving = _serving(homes, monkeypatch)
    monkeypatch.setattr(interactive, "plan_now", lambda record=False: PLAN)
    monkeypatch.setattr(interactive, "check_here", lambda plan: (True, "ok"))
    assert interactive.main(["check"]) == 0
    assert (eval_home / interactive.PLAN_NAME).exists() and not (serving / interactive.PLAN_NAME).exists()
    assert interactive.pinned() == PLAN["lanes"]
    monkeypatch.delenv(paths.SHARED_ENV)
    monkeypatch.setenv(paths.ENV_VAR, str(eval_home))
    assert interactive.plan_path() == eval_home / interactive.PLAN_NAME and interactive.pinned() == PLAN["lanes"]
    assert capacity.held_bytes() >= 0


def test_a_failed_check_clears_the_plan_from_the_serving_home(homes, monkeypatch):  # noqa: F811
    eval_home, _ = _serving(homes, monkeypatch)
    interactive.write(PLAN)
    monkeypatch.setattr(interactive, "plan_now", lambda record=False: PLAN)
    monkeypatch.setattr(interactive, "check_here", lambda plan: (False, "down"))
    assert interactive.main(["check"]) == 1
    assert not (eval_home / interactive.PLAN_NAME).exists()


def test_a_scratch_eval_home_is_still_refused(homes, monkeypatch, tmp_path):  # noqa: F811
    eval_home, _ = homes
    scratch = (tmp_path / "scratch")
    scratch.mkdir()
    monkeypatch.setenv(paths.ENV_VAR, str(scratch.resolve()))
    monkeypatch.setenv(paths.MACHINE_ENV, str(eval_home))
    monkeypatch.setenv(paths.MACHINE_FOR_ENV, str(scratch.resolve()))
    assert paths.machine_home() == eval_home
    with pytest.raises(interactive.NotOwnPlan):
        interactive.write(PLAN)


def test_a_serving_role_file_under_a_scratch_binding_is_still_refused(homes, monkeypatch):  # noqa: F811
    eval_home, serving = _serving(homes, monkeypatch)
    monkeypatch.setenv(paths.MACHINE_ENV, str(eval_home))
    monkeypatch.setenv(paths.MACHINE_FOR_ENV, str(serving))
    with pytest.raises(interactive.NotOwnPlan):
        interactive.write(PLAN)


GEN = Path(__file__).resolve().parents[1] / "scripts" / "launchd.sh"
BASE = "com.unxmaal.localharness-serving"
SET = ("gateway", "interactive", "mcp", "tts", "watchdog")


def _units(tmp_path, pids: dict, *, tail="", settle="0", log=True):
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    cases = []
    for unit in SET:
        pid, code = pids.get(unit, (123, 0))
        body = (f"\\tpid = {pid}\\n" if pid else "") + f"\\tlast exit code = {code}\\n"
        cases.append(f"*/{BASE}.{unit}) printf '{body}'; exit 0 ;;")
    (bin_ / "launchctl").write_text(
        '#!/bin/bash\nif [ "$1" = print-disabled ]; then exit 0; fi\ncase "$2" in\n' + "\n".join(cases) + "\nesac\nexit 113\n",
        encoding="utf-8")
    (bin_ / "launchctl").chmod(0o755)
    home = tmp_path / "serving-home"
    (home / "logs").mkdir(parents=True, exist_ok=True)
    if log:
        (home / "logs" / "interactive.log").write_text(tail, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LH_", "LOCALHARNESS"))}
    env.update(HOME=str(tmp_path / "user"), LOCALHARNESS_HOME=str(home), PATH=f"{bin_}:{env['PATH']}", LH_ROLE="serving",
               LH_EVAL_HOME=str(tmp_path / "eval"), LH_AUDIT_SETTLE_S=settle)
    return subprocess.run([shells.BASH, str(GEN), "audit-units"], capture_output=True, text=True, env=env, timeout=conftest.CHILD_RUN_S)


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS-only")
def test_audit_units_fails_on_a_unit_with_no_pid_and_a_non_zero_exit_and_prints_its_log_tail(tmp_path):
    got = _units(tmp_path, {"interactive": (None, 1)}, tail="line one\nNotOwnPlan: the interactive plan is x\n")
    assert got.returncode == 1
    assert f"{BASE}.interactive has no pid and last exited 1" in got.stderr
    assert "NotOwnPlan: the interactive plan is x" in got.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS-only")
def test_audit_units_passes_when_every_unit_holds_a_pid_or_exited_clean(tmp_path):
    assert _units(tmp_path, {"mcp": (None, 0), "tts": (456, 1)}).returncode == 0


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS-only")
def test_the_dry_run_names_the_home_that_owns_the_interactive_plan(tmp_path):
    bin_ = tmp_path / "fakebin"
    bin_.mkdir()
    (bin_ / "launchctl").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (bin_ / "launchctl").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LH_", "LOCALHARNESS"))}
    env.update(HOME=str(tmp_path / "user"), PATH=f"{bin_}:{env['PATH']}", LH_ROLE="serving",
               LOCALHARNESS_HOME=str(tmp_path / "eval-serving"), LH_EVAL_HOME=str(tmp_path / "eval"))
    got = subprocess.run([shells.BASH, str(GEN), "dry-run"], capture_output=True, text=True, env=env, timeout=conftest.CHILD_RUN_S)
    assert got.returncode == 0, got.stderr
    assert f"interactive.json is written by the serving home's interactive server, in the eval home: {tmp_path / 'eval'}/interactive.json" in got.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS-only")
def test_audit_units_says_so_when_a_crashed_unit_has_no_log(tmp_path):
    got = _units(tmp_path, {"interactive": (None, 1)}, log=False)
    assert got.returncode == 1 and "interactive.log" in got.stderr and "no log at" in got.stderr
