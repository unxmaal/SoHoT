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


def screened_waits(conn, now: float | None = None) -> dict[str, float]:
    """{name: days in the screened state} for each proposal waiting for a measurement, by the funnel's own clock."""
    from harness import funnel
    now = time.time() if now is None else now
    out = {}
    for p in conn.execute("SELECT p.id, p.name, p.first_seen, p.state_verdict_id, st.decided_at AS state_at FROM proposals p "
                          "JOIN verdicts st ON st.id = p.state_verdict_id WHERE p.state = 'screened'").fetchall():
        history = [dict(v) for v in conn.execute(
            "SELECT outcome, reopen_kind, decided_at FROM verdicts WHERE proposal_id = ? AND id <= ? ORDER BY id",
            (p["id"], p["state_verdict_id"]))]
        for v in history:
            v["reopen_kind"] = v["reopen_kind"] or ""
        start = funnel.entered(history, "screened") or p["state_at"] or p["first_seen"] or now
        out[p["name"]] = (now - start) / funnel.DAY
    return out


def expired(conn, now: float | None = None) -> dict[str, float]:
    """{name: days} of the screened proposals that have waited past MAX_AGE_D."""
    return {n: d for n, d in screened_waits(conn, now).items() if d > MAX_AGE_D}


def fresh(conn, rows: list[dict], now: float | None = None) -> list[dict]:
    """`rows` without the proposals expired; a row for a name this store does not hold stays."""
    try:
        gone = expired(conn, now)
    except _STORE_ERRORS:
        return rows
    return [r for r in rows if r["name"] not in gone] if gone else rows


def record(conn, now: float | None = None) -> dict[str, float]:
    """Say each expiry once as a cut, leaving the proposal's state and verdicts alone; what expired."""
    try:
        gone = expired(conn, now)
    except _STORE_ERRORS:
        return {}
    for name in gone:
        what = f"{name}: {EXPIRED}: waited past {MAX_AGE_D:g} d for a measurement"
        if not _said(conn, what):
            cuts.cut("queue_max_age_days", what, dropped=1, conn=conn)
    return gone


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
