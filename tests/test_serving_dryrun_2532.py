"""launchd.sh dry-run prints the serving home's install and changes nothing; an eval split hands the serving units over. #2532, #2322."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import shells
from harness import interactive

REPO = Path(__file__).resolve().parents[1]
GEN = REPO / "scripts" / "launchd.sh"
HANDED = {"gateway", "interactive", "mcp", "tts"}

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS-only")


def _fake_launchctl(tmp_path: Path) -> str:
    fake = tmp_path / "fakebin"
    fake.mkdir(exist_ok=True)
    log = tmp_path / "launchctl.log"
    (fake / "launchctl").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nexit 1\n', encoding="utf-8")
    (fake / "launchctl").chmod(0o755)
    return f"{fake}:{os.environ['PATH']}"


def _env(tmp_path: Path, **extra) -> dict:
    keep = {k: v for k, v in os.environ.items() if not k.startswith(("LH_", "LOCALHARNESS", "LLAMACPP", "INTERACTIVE_", "GATEWAY_"))}
    return {**keep, "HF_HOME": str(tmp_path / "hf"), "HOME": str(tmp_path / "user"), "PATH": _fake_launchctl(tmp_path), **extra}


def _run(tmp_path: Path, verb: str, **extra) -> subprocess.CompletedProcess:
    return subprocess.run([shells.BASH, str(GEN), verb], capture_output=True, text=True, env=_env(tmp_path, **extra))


def _dry(tmp_path: Path, home: str = "eval-serving", **extra) -> subprocess.CompletedProcess:
    return _run(tmp_path, "dry-run", LH_ROLE="serving", LOCALHARNESS_HOME=str(tmp_path / home), LH_EVAL_HOME=str(tmp_path / "eval"), **extra)


def _tree(root: Path) -> dict[str, bytes | None]:
    return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob("*"))
            if p.name not in ("launchctl.log",) and "fakebin" not in p.parts}


def test_the_dry_run_prints_units_labels_port_lanes_and_the_rollback(tmp_path):
    proc = _dry(tmp_path)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    for name in ("gateway", "interactive", "mcp", "tts", "watchdog"):
        assert f"com.unxmaal.localharness-serving.{name}" in out
    assert re.search(r"gateway 4000, interactive 8083", out)
    assert "lanes moved to the serving home: decide extract code" in out
    assert "run them back to back" in out
    assert "rollback" in out and "uninstall" in out and "LH_EVAL_SPLIT=0" in out
    for name in HANDED:
        assert f"com.unxmaal.localharness.{name} " in out, "the eval home's copy it retires is named"
    gives_up = out.split("units the eval home gives up")[1].split("lanes moved")[0]
    assert "localharness.worker " not in gives_up


def test_the_dry_run_changes_nothing_and_asks_launchctl_only_to_print(tmp_path):
    (tmp_path / "eval").mkdir()
    before = _tree(tmp_path)
    proc = _dry(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert _tree(tmp_path) == before, "the dry run wrote a file"
    assert not (tmp_path / "eval-serving").exists(), "the serving home was created"
    calls = (tmp_path / "launchctl.log").read_text(encoding="utf-8").splitlines()
    assert calls and all(c.split()[0] in ("print", "print-disabled") for c in calls), calls


def test_the_dry_run_does_not_write_the_role_file_a_real_install_keeps(tmp_path):
    _dry(tmp_path)
    assert not (tmp_path / "eval-serving" / "role").exists()


def test_the_dry_run_names_the_same_units_the_serving_role_lists(tmp_path):
    listed = _run(tmp_path, "units", LH_ROLE="serving", LOCALHARNESS_HOME=str(tmp_path / "eval-serving"), LH_EVAL_HOME=str(tmp_path / "eval"))
    want = {ln.split()[1] for ln in listed.stdout.splitlines() if ln.startswith("want ")}
    shown = set(re.findall(r"com\.unxmaal\.localharness-serving\.([a-z-]+) ", _dry(tmp_path).stdout))
    assert shown == want and want


def test_a_home_the_live_gate_would_refuse_is_reported_and_exits_1(tmp_path):
    proc = _dry(tmp_path, home="elsewhere")
    assert proc.returncode == 1
    assert "must be" in proc.stderr and "eval-serving" in proc.stderr


def test_dry_run_without_the_serving_role_exits_2_and_says_how(tmp_path):
    proc = _run(tmp_path, "dry-run", LOCALHARNESS_HOME=str(tmp_path / "eval"))
    assert proc.returncode == 2 and "LH_ROLE=serving" in proc.stderr


def test_a_lane_subset_and_ports_come_from_the_environment_the_install_would_see(tmp_path):
    out = _dry(tmp_path, INTERACTIVE_LANES="decide,extract", GATEWAY_PORT="4100", INTERACTIVE_PORT="8183").stdout
    assert "lanes moved to the serving home: decide extract (" in out and "gateway 4100, interactive 8183" in out


def test_the_scripts_default_lanes_are_the_interactive_servers(tmp_path):
    out = _dry(tmp_path).stdout
    assert f"lanes moved to the serving home: {' '.join(interactive.LANES)} (" in out


def _units(tmp_path: Path, **extra) -> set[str]:
    out = _run(tmp_path, "units", LOCALHARNESS_HOME=str(tmp_path / "eval"), **extra).stdout
    return {ln.split()[1] for ln in out.splitlines() if ln.startswith("want ")}


def test_an_eval_split_scheduler_gives_up_the_serving_units_and_keeps_its_watchdog(tmp_path):
    lone, split = _units(tmp_path), _units(tmp_path, LH_EVAL_SPLIT="1")
    assert HANDED <= lone and not HANDED & split
    assert lone - split == HANDED and "watchdog" in split and {"worker", "eval", "mlx"} <= split


def test_an_eval_split_does_not_change_the_interactive_node_role(tmp_path):
    assert _units(tmp_path, LH_ROLE="interactive", LH_EVAL_SPLIT="1") == {"interactive"}


def test_the_split_install_boots_out_the_units_it_hands_over():
    text = GEN.read_text(encoding="utf-8")
    assert re.search(r'LH_ROLE" = scheduler \] && \[ "\$\{LH_EVAL_SPLIT:-\}" = 1 \] && dropped="\$SERVING_HANDED_OVER"', text)
    assert re.search(r'if \[ "\$LH_ROLE" != scheduler \] \|\| \[ "\$\{LH_EVAL_SPLIT:-\}" = 1 \]; then drop_periodic', text)
