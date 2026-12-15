"""Queue the incumbent of each closed lane onto the holdout cases it has no draws on (#2229)."""
from __future__ import annotations

import hashlib
import json

REQUESTED_BY = "incumbent-fill"
PRIORITY = -10
#: How long a failed or cancelled fill of the same cases waits before it is queued again.
RETRY_S = 86400.0
DIR = "incumbent-fill"


def digest(cases) -> str:
    return hashlib.sha1("\n".join(sorted(cases)).encode()).hexdigest()[:10]


def title(gate) -> str:
    return f"fill {gate.lane}: {gate.inc_spec} on {len(gate.unmeasured)} unmeasured holdout cases [{digest(gate.unmeasured)}]"


def _skip(conn, gate, now: float) -> str:
    """'' when the fill may be queued; else why not. A done fill of these cases is final: its cases are the ones it could not measure."""
    from harness import job_state as js
    from harness import machine_scope
    here, mine = machine_scope.here(conn, "jobs.claimable")
    rows = conn.execute(f"SELECT id, state, finished_at FROM jobs WHERE requested_by = ? AND title = ? AND {here} "
                        "ORDER BY id DESC", (REQUESTED_BY, title(gate), *mine)).fetchall()
    for r in rows:
        if r["state"] != js.FAILED and r["state"] != js.CANCELLED:
            return f"job {r['id']} is {r['state']} for these cases"
    if rows and now - float(rows[0]["finished_at"] or 0) < RETRY_S:
        return f"job {rows[0]['id']} {rows[0]['state']} less than a day ago"
    return ""


def plan(conn, now: float, gates=None, lane: str = "") -> list[dict]:
    """One entry per lane the power gate closes whose incumbent lacks draws on holdout cases: the job it would queue, or why not."""
    from harness import lane_gate, lanes, reverify
    out = []
    for name, g in (lane_gate.gates(conn, lane) if gates is None else gates).items():
        if (lane and name != lane) or lanes.is_closed(name) or g is None or g.kind != "power" or not g.unmeasured or not g.inc_spec:
            continue
        out.append({"lane": name, "spec": g.inc_spec, "cases": len(g.unmeasured), "holdout": g.holdout,
                    "title": title(g), "skip": _skip(conn, g, now), "ids": list(g.unmeasured),
                    "argv": reverify.argv({"lane": name, "spec": g.inc_spec, "incumbent": ""}) + ["--split", "holdout"]})
    return out


def check(conn, *, now: float, dry_run: bool = False, add=None, held: bool = False, gates=None, lane: str = "") -> list[dict]:
    """Queue a holdout-only run of each closed lane's incumbent on the cases it lacks draws on; the entries, with the job id when queued."""
    from harness import job_state as js
    from harness import paths, workqueue
    from harness import memory_store as ms
    with ms.lend(conn):
        got = plan(conn, now, gates, lane)
    if dry_run or held:
        return got
    for e in got:
        if e["skip"]:
            continue
        path = paths.home() / DIR / f"{e['lane']}-{digest(e['ids'])}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(e["ids"]), encoding="utf-8")
        _, [job] = js.add_owned(conn, [([*e["argv"], "--only", str(path)], {
            "title": e["title"], "cwd": str(paths.REPO), "priority": PRIORITY, "requested_by": REQUESTED_BY})],
            lambda jobs: True, add or workqueue.add)
        e["job"] = job["id"]
    return got
