"""LH_ROLE=serving: its own home, labels and units, and the default role's plists unchanged. #2416, #2322."""
from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

import shells

REPO = Path(__file__).resolve().parents[1]
GEN = REPO / "scripts" / "launchd.sh"
SERVING = {"gateway", "interactive", "mcp", "tts", "watchdog"}

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS-only")


def _services() -> set[str]:
    return set(re.search(r'^SERVICES="([^"]+)"', GEN.read_text(encoding="utf-8"), re.M).group(1).split())


def _fake_launchctl(tmp_path: Path) -> str:
    fake = tmp_path / "fakebin"
    fake.mkdir(exist_ok=True)
    (fake / "launchctl").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (fake / "launchctl").chmod(0o755)
    return f"{fake}:{os.environ['PATH']}"


def _env(tmp_path: Path, **extra) -> dict:
    keep = {k: v for k, v in os.environ.items()
            if not k.startswith(("LH_", "LOCALHARNESS", "LLAMACPP", "INTERACTIVE_"))}
    return {**keep, "HF_HOME": str(tmp_path / "hf"), "HOME": str(tmp_path / "user"), "PATH": _fake_launchctl(tmp_path), **extra}


def _render(tmp_path: Path, out: str, script: Path = GEN, **extra) -> dict[str, bytes]:
    dest = tmp_path / out
    proc = subprocess.run([shells.BASH, str(script), "generate", str(dest)], capture_output=True, text=True,
                          env=_env(tmp_path, **extra))
    assert proc.returncode == 0, proc.stderr
    return {p.name: p.read_bytes() for p in sorted(dest.glob("*.plist"))}


def _serving(tmp_path: Path, **extra) -> dict[str, bytes]:
    return _render(tmp_path, "serving-units", LH_ROLE="serving", LOCALHARNESS_HOME=str(tmp_path / "serving"),
                   LH_EVAL_HOME=str(tmp_path / "eval"), **extra)


def _parsed(rendered: dict[str, bytes]) -> dict[str, dict]:
    return {name.removesuffix(".plist").rsplit(".", 1)[-1]: plistlib.loads(raw) for name, raw in rendered.items()}


def test_the_serving_role_renders_only_the_serving_units_with_per_home_labels(tmp_path):
    rendered = _serving(tmp_path)
    units = _parsed(rendered)
    assert set(units) == SERVING, "a unit outside the serving set leaked into the role"
    assert SERVING < _services()
    for name, unit in units.items():
        assert unit["Label"] == f"com.unxmaal.localharness-serving.{name}"
        assert not unit["Label"].startswith("com.unxmaal.localharness."), "the dotted prefix is the eval home's"
        assert unit["ProcessType"] == "Interactive" and "LowPriorityIO" not in unit


def test_serving_units_run_from_their_own_home_logs_and_release_link(tmp_path):
    home = tmp_path / "serving"
    for name, unit in _parsed(_serving(tmp_path)).items():
        env = unit["EnvironmentVariables"]
        assert env["LOCALHARNESS_HOME"] == str(home)
        assert env["LH_EVAL_HOME"] == str(tmp_path / "eval")
        assert env["LH_SHARED_MACHINE"] == "gpu-lease generation.lock gateway-key"
        assert unit["StandardOutPath"] == str(home / "logs" / f"{name}.log")
        assert unit["WorkingDirectory"] == str(home / "deploy")
        assert unit["ProgramArguments"][1] == str(home / "deploy" / "scripts" / f"serve-{name}.sh")
        assert env["PATH"].split(":")[0] == str(home / "bin"), "soh and lh in the unit are this home's release"


def test_the_serving_role_keeps_the_same_ports_and_keepalive_shape_as_the_default_units(tmp_path):
    serving = _parsed(_serving(tmp_path))
    default = _parsed(_render(tmp_path, "default-units", LOCALHARNESS_HOME=str(tmp_path / "eval")))
    for name in SERVING:
        for key in ("RunAtLoad", "KeepAlive", "StartCalendarInterval"):
            assert serving[name].get(key) == default[name].get(key), (name, key)


def test_the_role_is_kept_in_the_serving_home_and_never_in_the_eval_home(tmp_path):
    _serving(tmp_path)
    assert (tmp_path / "serving" / "role").read_text(encoding="utf-8").strip() == "serving"
    assert not (tmp_path / "eval" / "role").exists()


def test_the_serving_role_refuses_the_eval_home(tmp_path):
    home = tmp_path / "eval"
    proc = subprocess.run([shells.BASH, str(GEN), "generate", str(tmp_path / "out")], capture_output=True, text=True,
                          env=_env(tmp_path, LH_ROLE="serving", LOCALHARNESS_HOME=str(home), LH_EVAL_HOME=str(home)))
    assert proc.returncode == 2 and "its own LOCALHARNESS_HOME" in proc.stderr
    assert not (home / "role").exists(), "refused before the eval home's role file is overwritten"
    assert not (tmp_path / "out").exists()


def test_the_serving_role_names_no_eval_home_by_default(tmp_path):
    proc = subprocess.run([shells.BASH, str(GEN), "generate", str(tmp_path / "out")], capture_output=True, text=True,
                          env=_env(tmp_path, LH_ROLE="serving", LOCALHARNESS_HOME=str(tmp_path / "serving")))
    assert proc.returncode == 2 and "needs LH_EVAL_HOME" in proc.stderr and not (tmp_path / "serving" / "role").exists()


def test_the_units_command_lists_only_the_serving_set(tmp_path):
    env = _env(tmp_path, LH_ROLE="serving", LOCALHARNESS_HOME=str(tmp_path / "serving"),
               LH_EVAL_HOME=str(tmp_path / "eval"), LH_DEPLOY=str(tmp_path / "d"))
    proc = subprocess.run([shells.BASH, str(GEN), "units"], capture_output=True, text=True, env=env)
    assert {ln.split()[1] for ln in proc.stdout.splitlines() if ln.startswith("want ")} == SERVING


def test_the_shared_machine_resources_are_named_in_one_list():
    text = GEN.read_text(encoding="utf-8")
    assert re.search(r'^SHARED_MACHINE="gpu-lease generation\.lock gateway-key"$', text, re.M)


def test_a_serving_home_beside_a_scratch_eval_home_is_refused_by_the_live_gate(tmp_path):
    proc = subprocess.run([shells.BASH, str(GEN), "uninstall"], capture_output=True, text=True,
                          env=_env(tmp_path, LH_ROLE="serving", LOCALHARNESS_HOME=str(tmp_path / "eval-serving"),
                                   LH_EVAL_HOME=str(tmp_path / "eval")))
    assert proc.returncode != 0 and "is not the live home" in proc.stderr


def _uninstall(tmp_path: Path, serving_home: str):
    live = tmp_path / "user" / "localharness"
    env = _env(tmp_path, LH_ROLE="serving", LOCALHARNESS_HOME=str(tmp_path / "user" / serving_home), LH_EVAL_HOME=str(live))
    calls = tmp_path / "launchctl.calls"
    (tmp_path / "fakebin" / "launchctl").write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\nexit 1\n', encoding="utf-8")
    proc = subprocess.run([shells.BASH, str(GEN), "uninstall"], capture_output=True, text=True, env=env)
    return proc, (calls.read_text(encoding="utf-8").splitlines() if calls.exists() else [])


def test_the_serving_home_beside_the_live_eval_home_passes_the_gate_and_acts_on_its_own_labels(tmp_path):
    proc, calls = _uninstall(tmp_path, "localharness-serving")
    assert proc.returncode == 0, proc.stderr
    assert calls and all("com.unxmaal.localharness-serving." in c for c in calls if "bootout" in c)
    assert not any("com.unxmaal.localharness." in c for c in calls), "the eval home's units are not touched"


def test_a_serving_home_not_named_for_the_live_eval_home_is_refused(tmp_path):
    proc, calls = _uninstall(tmp_path, "elsewhere")
    assert proc.returncode != 0 and "is not the live home" in proc.stderr and calls == []


# --- the default role is untouched -----------------------------------------------------------------

#: Units this branch retires that origin/main still renders. #2438.
DROPPED = ("canary",)


def _main_script(tmp_path: Path) -> Path | None:
    got = subprocess.run(["git", "show", "origin/main:scripts/launchd.sh"], cwd=REPO, capture_output=True, text=True)
    if got.returncode != 0:
        return None
    where = tmp_path / "main" / "scripts"
    where.mkdir(parents=True)
    (where / "launchd.sh").write_text(got.stdout, encoding="utf-8")
    (where / "env.sh").write_bytes((REPO / "scripts" / "env.sh").read_bytes())
    return where / "launchd.sh"


@pytest.mark.parametrize("extra", [{}, {"LH_ROLE": "node"}, {"LH_ROLE": "interactive"}, {"LH_ROLE": "scheduler", "LH_WATCHDOG_ACT": "1"}],
                         ids=["default", "node", "interactive", "watchdog-act"])
def test_the_default_roles_render_byte_identical_to_main(tmp_path, extra):
    main = _main_script(tmp_path)
    if main is None:
        pytest.skip("origin/main is not fetched here")
    extra = {**extra, "LOCALHARNESS_HOME": str(tmp_path / "eval")}
    old = {n: raw for n, raw in _render(tmp_path, "old", script=main, **extra).items() if n.rsplit(".", 2)[-2] not in DROPPED}
    assert _render(tmp_path, "new", **extra) == old


def test_a_lone_install_keeps_every_unit_interactive_and_eval_units_yield_only_when_split(tmp_path):
    lone = _parsed(_render(tmp_path, "lone", LOCALHARNESS_HOME=str(tmp_path / "eval")))
    assert {u["ProcessType"] for u in lone.values()} == {"Interactive"}
    assert not any("LowPriorityIO" in u for u in lone.values())
    split = _parsed(_render(tmp_path, "split", LOCALHARNESS_HOME=str(tmp_path / "eval"), LH_EVAL_SPLIT="1"))
    eval_units = {"worker", "eval", "mlx", "discover"}
    assert {n for n, u in split.items() if u["ProcessType"] == "Background"} == eval_units
    assert all(split[n]["LowPriorityIO"] is True for n in eval_units)
    assert {u["ProcessType"] for n, u in split.items() if n not in eval_units} == {"Interactive"}


def test_the_serving_units_stay_interactive_even_when_the_eval_split_is_set(tmp_path):
    units = _parsed(_serving(tmp_path, LH_EVAL_SPLIT="1"))
    assert {u["ProcessType"] for u in units.values()} == {"Interactive"}


# --- both releases open both stores: additive-only serving migrations. Drafted for step 2. ------------

SERVING_TABLES = ("gateway_requests", "lane_probes")
#: The highest migration that exists today; serving migrations beyond it must be additive.
SERVING_FLOOR = 109
DESTRUCTIVE = re.compile(r"\b(DROP\s+(TABLE|COLUMN)|RENAME\s+(TO|COLUMN)|ALTER\s+COLUMN|DROP\s+CONSTRAINT)\b", re.I)


def non_additive_serving_migrations(directory: Path, floor: int = SERVING_FLOOR) -> list[str]:
    bad = []
    for path in sorted(directory.glob("v[0-9]*.py")):
        if int(path.stem[1:]) <= floor:
            continue
        text = path.read_text(encoding="utf-8")
        if any(t in text for t in SERVING_TABLES) and DESTRUCTIVE.search(text):
            bad.append(path.name)
    return bad


def test_serving_store_migrations_after_the_split_are_additive_only():
    where = REPO / "harness" / "memory_store" / "migrations"
    assert non_additive_serving_migrations(where) == []


def test_the_additive_check_names_a_migration_that_drops_a_serving_column(tmp_path):
    def migration(name: str, verb: str, rest: str) -> None:
        (tmp_path / name).write_text(f'def data(conn):\n    conn.execute("{verb} {rest}")\n', encoding="utf-8")

    migration("v110.py", "ALTER TABLE lane_probes DROP", "COLUMN note")
    migration("v111.py", "ALTER TABLE lane_probes ADD", "COLUMN note TEXT")
    migration("v112.py", "DROP", "TABLE eval_things")
    assert non_additive_serving_migrations(tmp_path) == ["v110.py"]
