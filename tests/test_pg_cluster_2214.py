"""The native test cluster starts from a queued job's bare environment and its log stays small. #2214"""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "test-pg.sh"
BASH = "/bin/bash"
BIN = Path("/opt/homebrew/opt/postgresql@16/bin")

pytestmark = pytest.mark.skipif(not (BIN / "postgres").exists(), reason="needs postgresql@16: brew install postgresql@16")


@pytest.fixture
def pg_home():
    home = Path(tempfile.mkdtemp(prefix="tpg"))
    yield home
    subprocess.run([BASH, str(SCRIPT), "stop"], env={"PATH": "/usr/bin:/bin", "SOHOT_TEST_PG_HOME": str(home)},
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.rmtree(home, ignore_errors=True)


def run(home, *args, locale=True):
    env = {"PATH": "/usr/bin:/bin", "HOME": os.environ["HOME"], "SOHOT_TEST_PG_HOME": str(home)}
    if locale:
        env["LANG"] = "en_US.UTF-8"
    return subprocess.run([BASH, str(SCRIPT), *args], env=env, text=True, capture_output=True, stdin=subprocess.DEVNULL)


def psql(home, sql):
    return subprocess.run([str(BIN / "psql"), "-h", str(home / "sock"), "-p", "55433", "-U", "discovery", "-d", "discovery", "-Atc", sql],
                          text=True, capture_output=True)


def test_the_cluster_starts_in_an_environment_with_no_locale(pg_home):
    got = run(pg_home, "ensure", locale=False)
    assert got.returncode == 0, got.stderr
    assert psql(pg_home, "select 1").stdout.strip() == "1"


def test_a_failed_start_says_why_on_stderr_because_a_gate_passs_own_log_is_deleted_with_it(pg_home):
    deep = pg_home / ("d" * 90)
    got = run(deep, "ensure")
    assert got.returncode != 0
    assert "did not start" in got.stderr and "FATAL" in got.stderr


def test_a_burst_of_failing_statements_does_not_write_their_text_to_the_log(pg_home):
    assert run(pg_home, "ensure").returncode == 0
    big = "select " + ", ".join(["1"] * 20000) + " from no_such_table"
    for _ in range(40):
        assert psql(pg_home, big).returncode != 0
    logs = [p for p in pg_home.rglob("*.log") if p.is_file()]
    assert sum(p.stat().st_size for p in logs) < 100_000
    assert not any("no_such_table" in p.read_text(encoding="utf-8") and "STATEMENT" in p.read_text(encoding="utf-8") for p in logs)


def test_a_restart_empties_the_startup_log_and_the_rotating_logs_are_a_bounded_set(pg_home):
    assert run(pg_home, "ensure").returncode == 0
    (pg_home / "pg.log").write_text("x" * 5_000_000, encoding="utf-8")
    assert run(pg_home, "stop").returncode == 0
    assert run(pg_home, "ensure").returncode == 0
    assert (pg_home / "pg.log").stat().st_size < 100_000
    opts = subprocess.run([BASH, "-c", f'eval "$(sed -n "/^server_opts/,/^}}/p" {SCRIPT})"; PG_HOME=h SOCK=s PORT=1 server_opts'],
                          text=True, capture_output=True).stdout
    assert "log_filename=pg-%a-%H.log" in opts and "log_truncate_on_rotation=on" in opts and "log_rotation_size=0" in opts
