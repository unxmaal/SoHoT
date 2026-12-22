"""`soh owner-ask add|remove|list`: candidates the owner asks to have measured whatever they cost (#2584)."""
from __future__ import annotations

from harness.commands.common import emit, err, note


def add_parser(sub) -> None:
    p = sub.add_parser("owner-ask", help="ask for a candidate to be measured whatever its size or GPU cost; the cost ceilings of #2576 lift for it")
    p.add_argument("action", choices=("add", "remove", "list"))
    p.add_argument("names", nargs="*", help="model, method or harness spec, as the measure queue names it")
    p.set_defaults(func=cmd_owner_ask)


def cmd_owner_ask(a) -> int:
    from harness import memory_store as ms
    from harness import owner_ask
    if a.action != "list" and not a.names:
        return err(f"owner-ask {a.action} needs at least one candidate name")
    conn = ms.connect()
    try:
        if a.action == "add":
            done = [owner_ask.add(conn, n) for n in a.names]
            note(f"asked to measure whatever it costs: {', '.join(done)}")
        elif a.action == "remove":
            done = [n for n in a.names if owner_ask.remove(conn, n)]
            note(f"ask withdrawn: {', '.join(done) or 'none of them was asked for'}")
        else:
            done = sorted(owner_ask.names(conn))
            note("\n".join(done) if done else "no standing ask")
    finally:
        conn.close()
    emit(names=done)
    return 0
