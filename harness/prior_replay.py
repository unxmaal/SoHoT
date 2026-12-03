"""Replay the public-evidence prior over stored code candidates (#2287)."""
from __future__ import annotations

import re
import time

from harness import public_prior

DAY = 86400.0
_LOOK = re.compile(r"(\d+) gained, (\d+) lost")


def _rows(conn, since: float) -> list[dict]:
    """Code weights seen or screened since `since`, each with the card facts and lineage the prior reads."""
    got = conn.execute(
        "SELECT p.id, p.name, p.resolved, p.lane, p.description, p.card_tags FROM proposals p "
        "WHERE p.lane = ? AND p.kind = 'weights' AND (p.first_seen >= ? OR EXISTS (SELECT 1 FROM verdicts v "
        "WHERE v.proposal_id = p.id AND v.tier = 'screen' AND v.decided_at >= ?)) ORDER BY p.id",
        (public_prior.LANE, since, since)).fetchall()
    parents: dict[int, list] = {}
    for r in conn.execute("SELECT proposal_id, parent, kind FROM lineage ORDER BY id"):
        parents.setdefault(r[0], []).append((r[1], r[2]))
    return [{"id": r[0], "name": r[1], "resolved": r[2], "lane": r[3], "description": r[4], "card_tags": r[5],
             "parents": parents.get(r[0], [])} for r in got]


def _first_look(conn, pid: int) -> tuple[int, int] | None:
    """(gained, lost) of the candidate's earliest stored paired verdict, whatever stopped it, or None when none was measured."""
    for (detail,) in conn.execute("SELECT detail FROM verdicts WHERE proposal_id = ? AND tier = 'adopt' "
                                  "ORDER BY id", (pid,)):
        got = _LOOK.search(detail or "")
        if got:
            return int(got.group(1)), int(got.group(2))
    return None


def replay(conn, *, days: float = 30.0, now: float | None = None, ctx=None) -> dict:
    """What the prior would have refused of the code candidates in the last `days` (0: every one stored), each judged without its own verdicts."""
    now = time.time() if now is None else float(now)
    ctx = ctx or public_prior.context(conn)
    out = {"days": days, "as_of": ctx.as_of, "incumbent": ctx.incumbent, "considered": 0, "fetched": 0, "refused": [],
           "refused_fetched": 0, "by_tier": {}, "promising": 0, "refused_promising": []}
    for row in _rows(conn, now - days * DAY if days else 0.0):
        fetched = conn.execute("SELECT 1 FROM verdicts WHERE proposal_id = ? AND tier = 'screen' LIMIT 1",
                               (row["id"],)).fetchone() is not None
        look = _first_look(conn, row["id"])
        promising = look is not None and look[0] > look[1]
        out["considered"] += 1
        out["fetched"] += fetched
        out["promising"] += promising
        got = public_prior.prior(row, ctx.without(row["name"]))
        if not got.refuse:
            continue
        out["refused"].append({"name": row["name"], "tier": got.tier, "why": got.why, "fetched": fetched})
        out["refused_fetched"] += fetched
        out["by_tier"][got.tier] = out["by_tier"].get(got.tier, 0) + 1
        if promising:
            out["refused_promising"].append({"name": row["name"], "look": look, "why": got.why})
    return out


def lines(got: dict) -> list[str]:
    span = f"last {got['days']:g} days" if got["days"] else "all stored"
    tiers = ", ".join(f"{t} {n}" for t, n in sorted(got["by_tier"].items())) or "none"
    out = [f"prior replay ({span}), incumbent {got['incumbent']}, scores as of {got['as_of']}",
           f"  {got['considered']} code candidates, {got['fetched']} fetched and screened",
           f"  refused {len(got['refused'])} ({tiers}); {got['refused_fetched']} of them were fetched",
           f"  {got['promising']} reached a paired look ahead of the incumbent; "
           f"{len(got['refused_promising'])} of those would be refused"]
    out += [f"    PROMISING REFUSED {r['name']} look {r['look']}: {r['why']}" for r in got["refused_promising"]]
    out += [f"    {r['name']}{' (fetched)' if r['fetched'] else ''}: {r['tier']}: {r['why'][:150]}" for r in got["refused"]]
    return out
