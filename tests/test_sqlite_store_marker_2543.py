"""A test marked sqlite_store works a private SQLite file in its own home, whatever backend the suite runs on. #2543, #2541."""
import sqlite3

import pytest

from harness import memory_store as ms, paths, store


@pytest.mark.sqlite_store
def test_a_sqlite_store_test_reads_and_writes_its_own_sqlite_file_under_any_suite_backend():
    assert store.backend() == store.SQLITE and not store.live()
    assert ms.db_path() == paths.home() / "discovery.db" and not store.home_postgres(None)
    conn = ms.connect()
    try:
        assert isinstance(conn, sqlite3.Connection)
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('t2543', 'x')")
        conn.commit()
    finally:
        conn.close()
    assert ms.db_path().is_file() and store.exists()
