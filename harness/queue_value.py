"""Measure-queue expiry and value floor: a candidate waiting past the age limit or a row under the gain floor leaves the queue as a cut, never a verdict (#2481)."""
from __future__ import annotations

import sqlite3
import time

from harness import cuts

#: Days a candidate may wait in one stage, ranked through screened, before it leaves the queue.
MAX_AGE_D = 14.0
#: Expected gain per cell per GPU-hour under which a measure row is not worth its GPU time.
MIN_KEY_PER_H = 0.0001
#: The stages whose wait is bounded; `soh funnel` names them.
STAGES = ("ranked", "fetched", "screened")

#: What a store read can raise when the store is a stub or older than this code.
_STORE_ERRORS = (AttributeError, sqlite3.Error, TypeError)

EXPIRED, BELOW_FLOOR = "expired", "below value floor"
EXPIRY_KNOB, FLOOR_KNOB = "queue_max_age_days", "measure_min_key"


def is_expired(state: str, days: float) -> bool:
    """Whether a proposal in `state` that has waited `days` on the funnel's clock is past the limit: queued (ranked, fetched) or screened."""
    return state in ("queued", "screened") and days > MAX_AGE_D


def waiting(conn, now: float | None = None, names=None, undownloaded: bool = False) -> list[dict]:
    """{name, resolved, stage, days} per queued or screened proposal, days by the funnel's own clock, which a reopen resets.

    `names` limits it to those proposals; `undownloaded` says the queued ones hold no weights, so none is looked for on disk.
    """
    from harness import downloads, funnel
    now = time.time() if now is None else now
    where, args = "", []
    if names is not None:
        names = sorted({n for n in names if n})
        if not names:
            return []
        marks = ",".join("?" * len(names))
        where, args = f" AND (p.name IN ({marks}) OR p.resolved IN ({marks}))", names + names
    out = []
    for p in conn.execute("SELECT p.id, p.name, p.resolved, p.state, p.first_seen, p.state_verdict_id, st.decided_at AS state_at "
                          "FROM proposals p JOIN verdicts st ON st.id = p.state_verdict_id "
                          "WHERE p.state IN ('queued', 'screened')" + where, args).fetchall():
        history = [dict(v) for v in conn.execute(
            "SELECT outcome, reopen_kind, decided_at FROM verdicts WHERE proposal_id = ? AND id <= ? ORDER BY id",
            (p["id"], p["state_verdict_id"]))]
        for v in history:
            v["reopen_kind"] = v["reopen_kind"] or ""
        stage, landed = "screened", None
        if p["state"] == "queued":
            held = not undownloaded and downloads.have(p["resolved"] or p["name"], conn)
            stage = "fetched" if held else "ranked"
            if held:
                landed = conn.execute("SELECT MAX(finished_at) FROM downloads WHERE proposal_id = ? AND state = 'complete'",
                                      (p["id"],)).fetchone()[0]
        start = funnel.began(history, p["state"], p["state_at"], p["first_seen"], landed) or now
        out.append({"name": p["name"], "resolved": p["resolved"] or "", "stage": stage, "days": (now - start) / funnel.DAY})
    return out


def screened_waits(conn, now: float | None = None) -> dict[str, float]:
    """{name: days in the screened state} for each proposal waiting for a measurement, by the funnel's own clock."""
    return {w["name"]: w["days"] for w in waiting(conn, now) if w["stage"] == "screened"}


def expired(conn, now: float | None = None, stages=("screened",), names=None, undownloaded: bool = False) -> dict[str, float]:
    """{name: days} of the proposals past MAX_AGE_D in `stages`."""
    return {w["name"]: w["days"] for w in waiting(conn, now, names, undownloaded)
            if w["stage"] in stages and w["days"] > MAX_AGE_D}


def keys(conn, now: float | None = None) -> set[str]:
    """The lowercased names and resolved ids of everything expired at any stage, as the disk names a candidate's weights."""
    try:
        gone = [w for w in waiting(conn, now) if w["days"] > MAX_AGE_D]
    except _STORE_ERRORS:
        return set()
    return {n.lower() for w in gone for n in (w["name"], w["resolved"]) if n}


def fresh(conn, rows: list[dict], now: float | None = None) -> list[dict]:
    """`rows` without the screened proposals expired; a row for a name this store does not hold stays."""
    try:
        gone = expired(conn, now)
    except _STORE_ERRORS:
        return rows
    return [r for r in rows if r["name"] not in gone] if gone else rows


def unexpired(conn, rows: list[dict], now: float | None = None, undownloaded: bool = True) -> list[dict]:
    """`rows` (by name, queued; `undownloaded` when the fetch queue holds them) without those waiting past MAX_AGE_D; no verdict is written."""
    try:
        gone = expired(conn, now, STAGES, names=[r["name"] for r in rows], undownloaded=undownloaded)
    except _STORE_ERRORS:
        return rows
    return [r for r in rows if r["name"] not in gone] if gone else rows


def record(conn, now: float | None = None) -> dict[str, float]:
    """Say each expiry once as a cut, leaving the proposal's state and verdicts alone; what expired."""
    try:
        gone = {w["name"]: w for w in waiting(conn, now) if w["days"] > MAX_AGE_D}
    except _STORE_ERRORS:
        return {}
    for name, w in gone.items():
        what = f"{name}: {EXPIRED}: waited past {MAX_AGE_D:g} d " + ("for a measurement" if w["stage"] == "screened" else f"at {w['stage']}")
        if not _said(conn, what):
            cuts.cut("queue_max_age_days", what, dropped=1, conn=conn)
    return {n: w["days"] for n, w in gone.items()}


def key_per_h(gain) -> float | None:
    """The row's expected gain per cell per GPU-hour, or None when it is unpriced."""
    return None if gain.key is None else gain.key * 60


def floor(rows: list[dict], gains: list) -> tuple[list[dict], list, list]:
    """(rows, gains, dropped gains): the pairs whose key is under MIN_KEY_PER_H leave; an unpriced row has no key and stays."""
    kept, kept_gains, dropped = [], [], []
    for row, g in zip(rows, gains):
        k = key_per_h(g)
        if k is not None and k < MIN_KEY_PER_H:
            dropped.append(g)
        else:
            kept.append(row)
            kept_gains.append(g)
    return kept, kept_gains, dropped


def record_floor(conn, dropped: list) -> None:
    """Say each row under the floor once per lane as a cut."""
    for g in dropped:
        what = f"{g.name} ({g.lane}): {BELOW_FLOOR} of {MIN_KEY_PER_H:g}/GPU-hour"
        if not _said(conn, what):
            cuts.cut("measure_min_key", what, dropped=1, conn=conn)


def _said(conn, what: str) -> bool:
    """Whether a cut already names `what`, so a drop is said once."""
    try:
        return bool(conn.execute(f"SELECT 1 FROM {cuts.TABLE} WHERE what = ? LIMIT 1", (what[:500],)).fetchone())
    except _STORE_ERRORS:
        return True
