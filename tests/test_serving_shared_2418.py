"""A serving home shares the eval home's gpu lease and generation.lock, labels its units by home, and audits them. #2418, #2322."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import shells
from harness import exclusive, install_env, monitor, paths, store, volume
from harness import watchdog as wd
from tests import conftest

REPO = Path(__file__).resolve().parents[1]
GEN = REPO / "scripts" / "launchd.sh"
SHARED = "gpu-lease generation.lock gateway-key"
BASE = "com.unxmaal.localharness"


@pytest.fixture
def homes(tmp_path, monkeypatch):
    for name in (paths.SHARED_ENV, paths.EVAL_HOME_ENV, paths.MACHINE_ENV, paths.MACHINE_FOR_ENV):
        monkeypatch.delenv(name, raising=False)
    eval_home, serving = tmp_path / "eval", tmp_path / "serving"
    for h in (eval_home, serving):
        h.mkdir()
    (serving / "role").write_text("serving\n", encoding="utf-8")
    return eval_home.resolve(), serving.resolve()


def _share(monkeypatch, eval_home):
    monkeypatch.setenv(paths.SHARED_ENV, SHARED)
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))


def _resolved(home):
    with paths.seated(home):
        with store.on_machine() as there:
            seated = paths.home()
        return exclusive.lock_path(), exclusive.holder_path(), paths.machine_home(), there, seated


def test_both_homes_resolve_the_same_gpu_lease_and_lock_when_the_machine_is_shared(homes, monkeypatch):
    eval_home, serving = homes
    _share(monkeypatch, eval_home)
    got = {h: _resolved(h) for h in (eval_home, serving)}
    assert got[eval_home] == got[serving]
    lock, holder, machine, there, seated = got[serving]
    assert lock == eval_home / "queue" / "generation.lock" and holder.parent == eval_home / "queue"
    assert machine == there == seated == eval_home


def test_the_serving_home_takes_the_lock_the_eval_home_holds(homes, monkeypatch):
    eval_home, serving = homes
    _share(monkeypatch, eval_home)
    with paths.seated(eval_home):
        fd = os.open(exclusive.lock_path(), os.O_RDWR | os.O_CREAT, 0o644)
        assert exclusive._take(fd)
    try:
        with paths.seated(serving):
            assert exclusive._taken(exclusive.lock_path()) and exclusive._taken(exclusive._lock_file())
    finally:
        exclusive._release(fd)
        os.close(fd)
    with paths.seated(serving):
        assert not exclusive._taken(exclusive.lock_path())
        assert not (serving / "queue" / "generation.lock").exists()


def test_without_the_variable_each_home_keeps_its_own_lock(homes):
    eval_home, serving = homes
    got = {h: _resolved(h) for h in (eval_home, serving)}
    assert got[eval_home][0] == eval_home / "queue" / "generation.lock"
    assert got[serving][0] == serving / "queue" / "generation.lock"
    assert got[serving][2:] == (serving, serving, serving)


@pytest.mark.parametrize("value", ["gateway-key", ""])
def test_a_list_naming_neither_the_lease_nor_the_lock_shares_nothing(homes, monkeypatch, value):
    eval_home, serving = homes
    monkeypatch.setenv(paths.SHARED_ENV, value)
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    with paths.seated(serving):
        assert paths.machine_home() == serving and exclusive.lock_path() == serving / "queue" / "generation.lock"


def test_the_machine_variable_for_a_scratch_home_still_wins(homes, monkeypatch, tmp_path):
    eval_home, serving = homes
    _share(monkeypatch, eval_home)
    live = (tmp_path / "live").resolve()
    monkeypatch.setenv(paths.MACHINE_ENV, str(live))
    monkeypatch.setenv(paths.MACHINE_FOR_ENV, str(serving))
    with paths.seated(serving):
        assert paths.machine_home() == live


def _labels(home):
    with paths.seated(home):
        return volume.prefix(), wd.label(), install_env.prefix(), monitor.label(), monitor.plist_path().name


def test_the_python_labels_follow_the_home_s_prefix(homes):
    eval_home, serving = homes
    assert _labels(eval_home) == (BASE, BASE, BASE, f"{BASE}.monit", f"{BASE}.monit.plist")
    s = f"{BASE}-serving"
    assert _labels(serving) == (s, s, s, f"{s}.monit", f"{s}.monit.plist")


def test_the_serving_home_s_labels_equal_the_ones_launchd_sh_renders(homes, tmp_path):
    if sys.platform != "darwin":
        pytest.skip("launchd is macOS-only")
    eval_home, serving = homes
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "launchctl").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (fake / "launchctl").chmod(0o755)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith(("LH_", "LOCALHARNESS"))},
           "HOME": str(tmp_path / "user"), "HF_HOME": str(tmp_path / "hf"), "PATH": f"{fake}:{os.environ['PATH']}",
           "LH_ROLE": "serving", "LOCALHARNESS_HOME": str(serving), "LH_EVAL_HOME": str(eval_home)}
    out = tmp_path / "plists"
    got = subprocess.run([shells.BASH, str(GEN), "generate", str(out)], capture_output=True, text=True, env=env)
    assert got.returncode == 0, got.stderr
    with paths.seated(serving):
        assert (out / f"{volume.prefix()}.gateway.plist").is_file() and f"{wd.label()}.watchdog" in (
            p.stem for p in out.glob("*.plist"))


def test_the_loaded_units_a_serving_home_stops_are_its_own(homes, monkeypatch):
    eval_home, serving = homes
    listing = f"1\t0\t{BASE}.gateway\n2\t0\t{BASE}-serving.gateway\n3\t0\t{BASE}-serving.mcp\n"

    class Ops:
        @staticmethod
        def run(argv):
            return subprocess.CompletedProcess(argv, 0, listing, "")

    with paths.seated(serving):
        assert set(volume.loaded(Ops)) == {f"{BASE}-serving.gateway", f"{BASE}-serving.mcp"}
    with paths.seated(eval_home):
        assert set(volume.loaded(Ops)) == {f"{BASE}.gateway"}


SERVING = {"gateway", "interactive", "mcp", "tts", "watchdog"}


def _audit(tmp_path, loaded: set[str], role="serving", disabled: set[str] = frozenset(), also: tuple[str, ...] = ()):
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    prefix = f"{BASE}-serving" if role == "serving" else BASE
    held = "|".join([f"*/{prefix}.{u}" for u in sorted(loaded)] + [f"*/{BASE}.{u}" for u in also]) or "NONE"
    off = "\\n".join(f'"{prefix}.{u}" => disabled' for u in sorted(disabled))
    (bin_ / "launchctl").write_text(
        f'#!/bin/bash\nif [ "$1" = print-disabled ]; then printf \'{off}\\n\'; exit 0; fi\n'
        f'case "$2" in {held}) exit 0 ;; esac\nexit 113\n', encoding="utf-8")
    (bin_ / "launchctl").chmod(0o755)
    home = tmp_path / "audit-home"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LH_", "LOCALHARNESS"))}
    env.update(HOME=str(tmp_path / "user"), LOCALHARNESS_HOME=str(home), PATH=f"{bin_}:{env['PATH']}", LH_ROLE=role,
               LH_EVAL_HOME=str(tmp_path / "eval"))
    return subprocess.run([shells.BASH, str(GEN), "audit-units"], capture_output=True, text=True, env=env, timeout=conftest.CHILD_RUN_S)


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS-only")
class TestServingAudit:
    def test_passes_on_the_full_serving_set(self, tmp_path):
        got = _audit(tmp_path, SERVING)
        assert got.returncode == 0, got.stderr

    def test_a_disabled_serving_unit_counts_as_present(self, tmp_path):
        assert _audit(tmp_path, SERVING - {"tts"}, disabled={"tts"}).returncode == 0

    def test_fails_on_a_missing_serving_unit_naming_it(self, tmp_path):
        got = _audit(tmp_path, SERVING - {"gateway"})
        assert got.returncode == 1 and "missing gateway" in got.stderr

    def test_fails_on_a_loaded_unit_outside_the_serving_set_naming_it(self, tmp_path):
        got = _audit(tmp_path, SERVING | {"worker"})
        assert got.returncode == 1 and "extra worker" in got.stderr

    def test_the_eval_home_s_units_are_not_the_serving_home_s_to_audit(self, tmp_path):
        assert _audit(tmp_path, SERVING, also=("worker", "eval")).returncode == 0

    def test_the_default_role_audits_its_own_set_too(self, tmp_path):
        assert _audit(tmp_path, {"interactive"}, role="interactive").returncode == 0
        assert _audit(tmp_path, {"interactive", "worker"}, role="interactive").returncode == 1
