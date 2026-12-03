"""`soh prior-replay`: what the public-evidence prior would have refused of the stored code candidates; the store read-only. #2287."""
from __future__ import annotations

from harness.commands.common import emit, note


def add_parser(sub) -> None:
    p = sub.add_parser("prior-replay", help="What the public-evidence prior would have refused of the stored code "
                       "candidates, and whether it refuses any that looked ahead of the incumbent")
    p.add_argument("--days", type=float, default=30.0, help="candidates seen or screened in the last N days (0: all stored)")
    p.add_argument("--db", default="", help="a store file to read instead of the home's store")
    p.set_defaults(func=cmd_prior_replay)


def cmd_prior_replay(a) -> int:
    from pathlib import Path

    from harness import live_audit, memory_store as ms, prior_replay
    conn = live_audit.open_readonly(Path(a.db) if a.db else ms.db_path())
    try:
        got = prior_replay.replay(conn, days=a.days)
    finally:
        conn.close()
    for line in prior_replay.lines(got):
        note(line)
    emit(not got["refused_promising"], **got)
    return 1 if got["refused_promising"] else 0
