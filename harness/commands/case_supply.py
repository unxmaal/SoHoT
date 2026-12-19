"""`soh case-supply status|run`: holdout cases written ahead of measurement so a lane under power is transient, not a resting state (#2482)."""
from __future__ import annotations

from harness.commands.common import emit, err, lent_store, note


def add_parser(sub) -> None:
    p = sub.add_parser("case-supply", help="top up each lane's holdout from its own synthesizer to lane_gate_power plus a margin; "
                       "status reads the last run of each lane")
    p.add_argument("action", nargs="?", choices=("status", "run"), default="status")
    p.add_argument("--lane", action="append", default=[], help="run: only this lane (repeatable)")
    p.add_argument("--dry-run", action="store_true", help="run: say what would be written, write nothing")
    p.set_defaults(func=cmd_case_supply)


def cmd_case_supply(a) -> int:
    from harness import case_supply
    if a.action == "status":
        try:
            got = case_supply.summary()
        except ValueError as exc:
            return err(f"case supply: the record cannot be read: {exc}")
        for s in got.values():
            note(case_supply.status_line(s))
        emit(lanes=got)
        return 0
    from harness import memory_store as ms
    if a.dry_run:
        with lent_store() as conn:
            done = case_supply.run(conn, a.lane or None, dry_run=True)
    else:
        conn = ms.connect()
        try:
            done = case_supply.run(conn, a.lane or None)
        finally:
            conn.close()
    for r in done:
        note(case_supply.line(r))
    emit(runs=done, dry_run=a.dry_run)
    return 0
