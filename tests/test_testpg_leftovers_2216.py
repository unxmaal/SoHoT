"""The test cluster's lock cannot be stolen live, a gate pass stops its own cluster, and the gate's seam names the cluster's files. #2216"""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path

import pytest

from harness import merge_gate as mg
from harness import paths
from tests import conftest
from tests.test_merge_gate_2110 import Suite, _pass, world  # noqa: F401 - the fixture

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "test-pg.sh"
BASH = "/bin/bash"

CRITICAL = r"""
eval "$(sed -n '/^dead()/,/^}/p;/^locked()/,/^}/p' "$SCRIPT")"
mkdir() { command mkdir "$@" || return; sleep 3; }
ln() { command ln "$@" || return; sleep 3; }
section() {
  ( locked || exit 1
    command mkdir "$DIR/in" 2>/dev/null || echo overlap >> "$DIR/overlap"
    sleep 3
    command rmdir "$DIR/in" )
}
"""


def _race(tmp_path, lock):
    (tmp_path / "pg").mkdir()
    prog = f'SCRIPT={SCRIPT}; DIR={tmp_path}; LOCK={tmp_path}/pg/{lock}\n{CRITICAL}\nsection & sleep 0.3; section & wait\n'
    got = subprocess.run([BASH, "-c", prog], text=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=conftest.CHILD_RUN_S)
    return got, tmp_path / "overlap"


def test_a_waiter_never_steals_a_lock_whose_holder_is_alive_and_has_not_finished_taking_it(tmp_path):
    got, overlap = _race(tmp_path, "lock")
    assert got.returncode == 0, got.stderr
    assert not overlap.exists()


def test_a_lock_left_by_a_dead_holder_is_stolen_once_and_the_next_comer_gets_it(tmp_path):
    (tmp_path / "pg").mkdir()
    dead = subprocess.run([BASH, "-c", "echo $$"], text=True, capture_output=True).stdout.strip()
    (tmp_path / "pg" / "lock").symlink_to(dead)
    prog = f'SCRIPT={SCRIPT}; LOCK={tmp_path}/pg/lock\neval "$(sed -n \'/^dead()/,/^}}/p;/^locked()/,/^}}/p\' "$SCRIPT")"\nlocked && echo got\n'
    got = subprocess.run([BASH, "-c", prog], text=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=conftest.CHILD_RUN_S)
    assert got.stdout.strip() == "got", got.stderr
    assert not (tmp_path / "pg" / "lock").exists() and not (tmp_path / "pg" / "lock").is_symlink()


def test_a_stealer_killed_mid_steal_does_not_wedge_the_next_ensure(tmp_path):
    pg = tmp_path / "pg"
    pg.mkdir()
    dead = subprocess.run([BASH, "-c", "echo $$"], text=True, capture_output=True).stdout.strip()
    (pg / "lock").symlink_to(dead)
    load = f'SCRIPT={SCRIPT}; LOCK={pg}/lock\neval "$(sed -n \'/^dead()/,/^}}/p;/^locked()/,/^}}/p\' "$SCRIPT")"\n'
    slow = load + 'mkdir() { command mkdir "$@" || return; sleep 30; }\nln() { command ln "$@" || return; sleep 30; }\nlocked\n'
    stealer = subprocess.Popen([BASH, "-c", slow], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        if (pg / "lock.steal").exists() or (pg / "lock.steal").is_symlink():
            break
        time.sleep(0.1)
    stealer.kill()
    stealer.wait()
    assert (pg / "lock.steal").exists() or (pg / "lock.steal").is_symlink()
    nxt = subprocess.Popen([BASH, "-c", load + "locked && echo got"], text=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = nxt.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        nxt.kill()
        nxt.communicate()
        pytest.fail("ensure waited on the dead stealer's lock.steal")
    assert out.strip() == "got", err


STUB = '#!/bin/sh\necho "$1 $LOCALHARNESS_HOME [$SOHOT_TEST_PG_HOME]" >> "$STUB_LOG"\n'


class Clustered(Suite):
    """A suite whose test-postgres step leaves a running cluster under the pass's scratch home."""

    def __call__(self, argv, cwd, env, capture=False):
        if "test-postgres" in " ".join(argv):
            data = Path(env[paths.ENV_VAR]) / "test-pg" / "data"
            data.mkdir(parents=True)
            (data / "postmaster.pid").write_text("1\n", encoding="utf-8")
        return super().__call__(argv, cwd, env, capture)


@pytest.mark.parametrize("fails, state", [("", mg.SUCCESS), ("test-postgres", mg.FAILURE), ("mutation changed", mg.FAILURE)])
def test_a_pass_stops_the_cluster_it_started_under_its_own_home_whether_it_passed_or_failed(world, tmp_path, monkeypatch, fails, state):
    log = tmp_path / "stub.log"
    monkeypatch.setenv("STUB_LOG", str(log))
    monkeypatch.setenv("SOHOT_TEST_PG_HOME", "/shared/test-pg")
    world["pr"](7, {"harness/store_x.py": "x\n", "scripts/test-pg.sh": STUB})
    rows, _ = _pass(world, Clustered(fails=fails), only=7)
    assert rows[0]["state"] == state
    stops = log.read_text(encoding="utf-8").splitlines()
    assert len(stops) == 1 and stops[0].startswith("stop ") and stops[0].endswith(" []"), stops
    assert "/home " in stops[0]


def test_a_pass_that_started_no_cluster_stops_none(world, tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "stub.log"))
    world["pr"](7, {"x": "x\n", "scripts/test-pg.sh": STUB})
    _pass(world, only=7)
    assert not (tmp_path / "stub.log").exists()


def test_a_cluster_that_will_not_stop_does_not_change_the_verdict(world, monkeypatch):
    world["pr"](7, {"harness/store_x.py": "x\n", "scripts/test-pg.sh": "#!/bin/sh\nexit 1\n"})
    rows, _ = _pass(world, Clustered(), only=7)
    assert rows[0]["state"] == mg.SUCCESS


@pytest.mark.parametrize("path", ["scripts/test-pg.sh", "tests/pg_retry.py", "tests/pg_guard.py", "tests/conftest.py", "Makefile"])
def test_the_gate_runs_the_postgres_suite_for_a_change_to_the_test_clusters_own_files(path):
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert re.search(mg._SEAM.search(ci).group(1), path)
    assert (ROOT / path).exists()


def test_a_stop_that_times_out_is_written_to_the_passs_log_and_the_verdict_stands(world, monkeypatch):
    real = subprocess.run

    def run(argv, *a, **kw):
        if argv[:1] == ["bash"] and argv[-1:] == ["stop"]:
            raise subprocess.TimeoutExpired(argv, 60)
        return real(argv, *a, **kw)

    monkeypatch.setattr(mg.subprocess, "run", run)
    head = world["pr"](7, {"harness/store_x.py": "x\n", "scripts/test-pg.sh": STUB})
    rows, _ = _pass(world, Clustered(), only=7)
    assert rows[0]["state"] == mg.SUCCESS
    assert "the test cluster did not stop" in mg.log_path(head).read_text(encoding="utf-8")
