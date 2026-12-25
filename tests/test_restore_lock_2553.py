"""The store restore waits a bounded time for a lock, then fails whole with nothing changed, so a long transaction cannot stall every client. #2553."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from harness import monitor, store_service
from tests import conftest

PG_BIN = next((b for b in (os.path.dirname(shutil.which("psql") or ""), "/opt/homebrew/opt/postgresql@16/bin") if b and (Path(b) / "psql").exists()), "")
needs_pg = pytest.mark.skipif(not (PG_BIN and os.environ.get("PGHOST")), reason="needs psql and the test Postgres the PG* variables name (make test-postgres)")


def test_the_restore_sets_a_bounded_lock_timeout_in_the_same_transaction_before_it_drops_anything(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor, "live_home", lambda *a, **k: True)
    seen = []

    def run(argv, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")
    dump = tmp_path / "s.dump"
    dump.write_bytes(b"x")
    store_service.restore(dump, run=run)
    psql = next(a for a in seen if "psql" in a)
    cmds = [psql[i + 1] for i, a in enumerate(psql) if a == "-c"]
    assert "-1" in psql and cmds[0] == f"SET LOCAL lock_timeout = '{int(store_service.RESTORE_LOCK_TIMEOUT_S * 1000)}ms'" and cmds[1] == store_service.DROP_TABLES


def _psql(db: str, sql: str, **kw):
    return subprocess.run([f"{PG_BIN}/psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-d", db, "-c", sql], capture_output=True, text=True, timeout=conftest.CHILD_RUN_S, **kw)


@needs_pg
def test_a_restore_blocked_by_an_open_transaction_fails_fast_changing_nothing_and_succeeds_once_it_ends(tmp_path, monkeypatch):
    monkeypatch.delenv("PGOPTIONS", raising=False)
    scratch = f"restore_lock_{os.getpid()}"
    assert _psql("postgres", f"CREATE DATABASE {scratch}").returncode == 0
    holder = None
    try:
        assert _psql(scratch, "CREATE TABLE t(a int); INSERT INTO t VALUES (1)").returncode == 0
        dump = tmp_path / "s.dump"
        with open(dump, "wb") as out:
            subprocess.run([f"{PG_BIN}/pg_dump", "-Fc", scratch], stdout=out, check=True, env=os.environ, timeout=conftest.CHILD_RUN_S)
        assert _psql(scratch, "INSERT INTO t VALUES (2)").returncode == 0

        def run(argv, **kw):
            at = argv.index(store_service.CONTAINER) + 1
            cmd = [f"{PG_BIN}/{argv[at]}", *argv[at + 1:]]
            if "-d" in cmd:
                cmd[cmd.index("-d") + 1] = scratch
            return subprocess.run(cmd, **kw)
        monkeypatch.setattr(monitor, "live_home", lambda *a, **k: True)
        monkeypatch.setattr(store_service, "RESTORE_LOCK_TIMEOUT_S", 1.0)
        holder = subprocess.Popen([f"{PG_BIN}/psql", "-X", "-q", "-d", scratch, "-c", "BEGIN; LOCK TABLE t IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(60);"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if _psql(scratch, "SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation WHERE c.relname = 't' AND l.granted").stdout.strip() not in ("", "0"):
                break
            time.sleep(0.1)
        with pytest.raises(RuntimeError, match="lock timeout"):
            store_service.restore(dump, run=run)
        assert _psql(scratch, "SELECT count(*) FROM t").stdout.strip() == "2"
        holder.kill()
        holder.wait()
        store_service.restore(dump, run=run)
        assert _psql(scratch, "SELECT count(*) FROM t").stdout.strip() == "1"
    finally:
        if holder is not None and holder.poll() is None:
            holder.kill()
            holder.wait()
        _psql("postgres", f"DROP DATABASE IF EXISTS {scratch} WITH (FORCE)")
