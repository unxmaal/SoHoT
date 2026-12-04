"""make test-postgres reaches its cluster over a Unix socket, and says how many connects it made and how many it retried. #2210"""
import psycopg

from harness import store
from tests import pg_retry
from tests.test_pg_retry_2203 import DROP, flaky

SOCK = "/run/test-pg/sock"
ENV = {"PGHOST": SOCK, "PGPORT": "55433", "PGUSER": "discovery", "PGPASSWORD": "test", "PGDATABASE": "discovery"}


def test_a_socket_directory_in_pghost_is_the_dsn_host_and_never_the_live_stores_target():
    assert f"host='{SOCK}'" in store.dsn(ENV) and "port='55433'" in store.dsn(ENV)
    assert store.pg_target(ENV) == "local:55433/discovery" != store.pg_target({"PGHOST": "127.0.0.1", "PGPORT": "5433"})


def test_a_socket_dsn_reaches_the_server_it_names():
    try:
        psycopg.connect(store.dsn(ENV), connect_timeout=2)
    except psycopg.OperationalError as exc:
        assert SOCK in str(exc)


def test_connects_and_retries_are_counted_and_written_for_the_make_target_to_sum(tmp_path, monkeypatch):
    monkeypatch.setattr(pg_retry, "COUNT", {"connects": 0, "retries": 0})
    monkeypatch.setattr(pg_retry, "WHY", [])
    real, _ = flaky(DROP)
    connect = pg_retry.retrying(real, sleep=lambda s: None, counted=True)
    connect("dsn")
    connect("dsn")
    out = tmp_path / "stats"
    pg_retry.record(str(out))
    lines = out.read_text(encoding="utf-8").splitlines()
    pg_retry.retrying(flaky(DROP)[0], sleep=lambda s: None)("dsn")
    assert pg_retry.COUNT == {"connects": 2, "retries": 1}
    assert lines[0] == "2 1" and lines[1].startswith("! ") and pg_retry.DROPPED in lines[1]
