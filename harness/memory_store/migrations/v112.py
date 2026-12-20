"""Schema 112: technique_triage.repairs, the redrafts a refused technique draft has had since its drafter version. #2508."""
from __future__ import annotations

from harness.memory_store.schema import _columns

VERSION = 112


def columns(conn) -> None:
    if "repairs" not in _columns(conn, "technique_triage"):
        conn.execute("ALTER TABLE technique_triage ADD COLUMN repairs INTEGER NOT NULL DEFAULT 0")
