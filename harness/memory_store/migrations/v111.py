"""Schema 111: technique_triage.draft_version, so a row drafted before the prompt and the same-as check changed is drafted again. #2508."""
from __future__ import annotations

from harness.memory_store.schema import _columns

VERSION = 111


def columns(conn) -> None:
    if "draft_version" not in _columns(conn, "technique_triage"):
        conn.execute("ALTER TABLE technique_triage ADD COLUMN draft_version INTEGER NOT NULL DEFAULT 0")
