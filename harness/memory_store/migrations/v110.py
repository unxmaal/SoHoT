"""Schema 110: job_runs, one row per run of a job, so a restart keeps the run before it. #2452."""
from __future__ import annotations

VERSION = 110


def columns(conn) -> None:
    from harness.memory_store.schema import JOB_RUNS_DDL
    for stmt in JOB_RUNS_DDL.strip().split(";"):
        if stmt.strip():
            conn.execute(stmt.strip())
