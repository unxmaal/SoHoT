"""The leak guard fails the test that left a connection idle in a transaction, a setting or a lock, naming it. #2212."""
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from harness import memory_store as ms, store
from tests import conftest, pg_guard

REPO = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.postgres
NODE = "tests/test_planted.py::test_the_planted_leaker"


@pytest.fixture
def admin(_pg_schema):
    import psycopg
    if store.backend() != store.POSTGRES:
        pytest.skip("needs a live Postgres: make test-postgres")
    return conftest._admin(store.dsn(), psycopg), _pg_schema


def _found(admin):
    conn, schema = admin
    return pg_guard.leaks(conn, schema, os.environ["PGAPPNAME"], NODE)


def test_a_clean_test_leaves_nothing_to_report(admin):
    c = ms.connect()
    c.execute("SELECT 1").fetchall()
    c.close()
    ms.connect().execute("SELECT 1").fetchall()
    assert _found(admin) == []


def test_a_pooled_connection_left_in_a_transaction_with_a_setting_and_a_lock_is_named(admin):
    held = ms.connect()
    held.execute("SET statement_timeout = 4321")
    held.execute("SELECT pg_advisory_lock(2212)")
    found = _found(admin)
    assert len(found) == 1 and found[0].startswith(NODE)
    for what in ("idle in transaction", "statement_timeout = 4321", "advisory lock"):
        assert what in found[0]
    assert store.pooled_out() == []
    held.close()
    assert _found(admin) == []


def test_a_real_connection_left_idle_in_a_transaction_or_holding_a_lock_is_named_and_ended(admin):
    import psycopg
    conn, schema = admin
    stray = psycopg.connect(store.dsn(), autocommit=False)
    stray.execute(f"CREATE TABLE {schema}.planted (x int)")
    pid = stray.info.backend_pid
    found = _found(admin)
    assert len(found) == 1 and NODE in found[0] and f"backend {pid}" in found[0] and "idle in transaction" in found[0]
    for _ in range(50):
        if conn.execute("SELECT count(*) FROM pg_stat_activity WHERE pid = %s", (pid,)).fetchone()[0] == 0:
            break
        time.sleep(0.1)
    else:
        pytest.fail(f"backend {pid} was not ended")


def _run_planted(tmp_path, body):
    (tmp_path / "test_planted.py").write_text(textwrap.dedent(body), encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTEST_XDIST_WORKER", None)
    return subprocess.run([sys.executable, "-m", "pytest", str(tmp_path), "-p", "tests.conftest", "-p", "no:cacheprovider",
                           "-p", "no:xdist", "-m", "", "-q", "--rootdir", str(tmp_path)],
                          cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8", timeout=conftest.NESTED_RUN_S)


@pytest.mark.nested_run
def test_a_planted_leaking_test_fails_by_name_and_its_clean_twin_passes(admin, tmp_path):
    ran = _run_planted(tmp_path, '''
        from harness import memory_store as ms
        KEPT = []

        def test_the_planted_leaker():
            KEPT.append(ms.connect())
            KEPT[0].execute("SET statement_timeout = 99")

        def test_the_clean_twin():
            c = ms.connect()
            c.execute("SELECT 1")
            c.close()
        ''')
    out = ran.stdout + ran.stderr
    assert ran.returncode == 1, out
    assert "test_planted.py::test_the_planted_leaker left a pooled connection" in out and "statement_timeout = 99" in out
    assert "1 failed" in out and "1 passed" in out or "1 error" in out, out
    assert "test_the_clean_twin" not in out.split("short test summary info")[-1], out
