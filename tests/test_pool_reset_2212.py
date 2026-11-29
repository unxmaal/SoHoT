"""A pooled Postgres connection goes back as it came: nothing a borrower did reaches the next one. #2212."""
import pytest

from harness import store
from tests import pg_guard

pytestmark = [pytest.mark.postgres, pytest.mark.real_connect]


@pytest.fixture
def one_pool():
    if store.backend() != store.POSTGRES:
        pytest.skip("needs a live Postgres: make test-postgres")
    store.drop_pool()
    store.use_pool(1)
    yield
    store.drop_pool()


def _dirty(raw):
    """Every way a borrower can leave a connection, the client's attributes and the server's session state."""
    import psycopg
    from psycopg.rows import dict_row, tuple_row
    raw.autocommit = True
    raw.execute("SET statement_timeout = 1234")
    raw.execute("CREATE TEMP TABLE leftover (x int)")
    raw.execute("SELECT pg_advisory_lock(4242)")
    raw.execute("LISTEN leftover_channel")
    raw.execute("PREPARE leftover_stmt AS SELECT 1")
    raw.execute("BEGIN")
    raw.execute("DECLARE leftover_cursor CURSOR WITH HOLD FOR SELECT 1")
    raw.execute("COMMIT")
    cur = psycopg.Cursor(raw, row_factory=tuple_row)
    for _ in range(3):
        cur.execute("SELECT 7 AS n WHERE 1 = %s", (1,), prepare=True)
    raw.row_factory = dict_row
    raw.cursor_factory = psycopg.Cursor
    raw.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
    raw.read_only = True
    raw.deferrable = True
    raw.prepare_threshold = 0
    raw.prepared_max = 3
    raw.execute("BEGIN")
    raw.execute("SELECT 1")


def test_a_returned_connection_is_back_to_default_every_way_a_borrower_can_dirty_it(one_pool):
    c = store.postgres_connect()
    raw = c._conn
    defaults = {n: getattr(raw, n) for n in store._ATTRS}
    _dirty(raw)
    seen = " | ".join(pg_guard.dirt(raw))
    for what in ("idle in transaction", "statement_timeout = 1234", "temp table leftover", "advisory lock",
                 "LISTEN leftover_channel", "held cursor leftover_cursor", "prepared statement leftover_stmt"):
        assert what in seen, (what, seen)
    assert {n: getattr(raw, n) for n in store._ATTRS} != defaults
    c.close()
    again = store.postgres_connect()
    assert again._conn is raw
    assert pg_guard.dirt(raw) == []
    assert {n: getattr(raw, n) for n in store._ATTRS} == defaults
    assert defaults["autocommit"] is False and defaults["read_only"] is None and defaults["isolation_level"] is None
    assert raw.execute("SHOW statement_timeout").fetchone()[0] == "0"
    again.close()


def test_psycopgs_prepared_cache_is_cleared_with_the_server_side_statements(one_pool):
    import psycopg
    from psycopg.rows import tuple_row
    c = store.postgres_connect()
    raw = c._conn
    cur = psycopg.Cursor(raw, row_factory=tuple_row)
    for _ in range(3):
        cur.execute("SELECT 7 AS n WHERE 1 = %s", (1,), prepare=True)
    assert raw.execute("SELECT count(*) FROM pg_prepared_statements").fetchone()[0] >= 1
    assert raw._prepared._names
    c.close()
    c = store.postgres_connect()
    assert c._conn is raw and not raw._prepared._names
    cur = psycopg.Cursor(raw, row_factory=tuple_row)
    for _ in range(3):
        assert cur.execute("SELECT 7 AS n WHERE 1 = %s", (1,), prepare=True).fetchone() == (7,)
    c.close()


def test_a_connection_that_will_not_reset_is_dropped_and_the_next_borrow_still_works(one_pool):
    import psycopg
    c = store.postgres_connect()
    pid = c._conn.info.backend_pid
    with psycopg.connect(store.dsn(), autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
    c.close()
    again = store.postgres_connect()
    assert again.execute("SELECT 1 AS one").fetchone()["one"] == 1
    assert again._conn.info.backend_pid != pid
    again.close()


def test_a_read_only_service_connection_is_pooled_and_stays_read_only(one_pool):
    import psycopg
    c = store.postgres_connect(read_only=True)
    raw = c._conn
    assert c._release is not None and raw.execute("SHOW transaction_read_only").fetchone()[0] == "on"
    raw.execute("SET default_transaction_read_only = off")
    raw.commit()
    assert raw.execute("SHOW transaction_read_only").fetchone()[0] == "off"
    c.close()
    c = store.postgres_connect(read_only=True)
    assert c._conn is raw and raw.execute("SHOW transaction_read_only").fetchone()[0] == "on"
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        raw.execute("CREATE TABLE nope_2212 (x int)")
    c.close()


def test_the_pool_serves_only_the_server_it_was_built_for(one_pool, monkeypatch):
    with monkeypatch.context() as m:
        m.setenv("PGDATABASE", "somewhere_else")
        assert store._borrow(False) is None
    got = store.postgres_connect()
    assert got._release is not None
    got.close()


def test_a_borrow_past_the_pool_waits_in_a_service_and_connects_in_the_test_suite(one_pool):
    import threading
    store.drop_pool()
    store.use_pool(1, spare_connects=0.2)
    held = store.postgres_connect()
    spare = store.postgres_connect()
    assert held._release is not None and spare._release is None
    got = []
    t = threading.Thread(target=lambda: got.append(store.postgres_connect()._release))
    t.start()
    t.join()
    assert got == [None]
    spare.close()
    held.close()
