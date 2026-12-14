"""Cancel the queued reverify and incumbent-fill jobs of a parked lane, the reason on each row. #2465."""
from __future__ import annotations

import time

from harness import lanes
from harness import job_state as js


def lane_of(job: dict) -> str:
    """The lane an evals.run job names with --modality, else ''."""
    argv = [str(a) for a in job.get("argv") or []]
    for i, a in enumerate(argv):
        if a == "--modality" and i + 1 < len(argv):
            return lanes.canonical(argv[i + 1])
        if a.startswith("--modality="):
            return lanes.canonical(a.partition("=")[2])
    return ""


def queued(conn) -> list[dict]:
    """Each pending or paused reverify or incumbent-fill job whose lane is parked, with its `lane`."""
    from harness import incumbent_fill, reverify
    from harness import workqueue as wq
    who = (reverify.REQUESTED_BY, incumbent_fill.REQUESTED_BY)
    rows = wq._select(conn, "WHERE state IN (?, ?) AND requested_by IN (?, ?)", (js.PENDING, js.PAUSED, *who))
    return [{**j, "lane": lane} for j in rows if lanes.is_parked(lane := lane_of(j))]


def cancel(conn, dry_run: bool = False, now: float | None = None) -> list[dict]:
    """The jobs queued() names, each moved to cancelled with the lane's parking reason; with dry_run nothing is written."""
    got = queued(conn)
    if dry_run:
        return got
    now = time.time() if now is None else now
    done = []
    for j in got:
        why = lanes.parked(j["lane"])[0]
        note = f"cancelled at {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}: the {j['lane']} lane is parked ({why})"
        if js.move(conn, j["id"], j["state"], js.CANCELLED, js.CANCEL, note, finished_at=now):
            done.append({**j, "state": js.CANCELLED, "note": note})
    conn.commit()
    return done
