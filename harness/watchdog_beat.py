"""The watchdog's last completed run and its deadline: a hung run is bounded, and a stale beat is a Needs-you item (#2487)."""
from __future__ import annotations

import contextlib
import faulthandler
import json
import os
import sys
from pathlib import Path

from harness import atomic_file

NAME = "watchdog-beat.json"

STALE_S = 1200.0

WAKE_DEADLINE_S = 600.0


def path() -> Path:
    from harness import paths
    return paths.home() / "serving" / NAME


def last(file: Path | None = None) -> dict | None:
    """{"at": last completed run or None, "started": a run begun and not finished or None, "pid"}; None when never recorded; ValueError when unreadable."""
    p = file or path()
    if not p.exists():
        return None
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"the watchdog beat cannot be read: {exc}") from exc
    try:
        got = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"the watchdog beat cannot be read: {exc}") from exc
    if not isinstance(got, dict):
        raise ValueError("the watchdog beat cannot be read: not an object")
    return got


def _write(row: dict) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(row), encoding="utf-8")
    atomic_file.replace(tmp, p)


def start(now: float) -> None:
    """A run began: its time beside the last completed one, which stays."""
    try:
        prev = (last() or {}).get("at")
    except ValueError:
        prev = None
    _write({"at": prev, "started": now, "pid": os.getpid()})


def finish(now: float) -> None:
    """A run completed."""
    _write({"at": now, "started": None, "pid": os.getpid()})


def unfinished() -> bool:
    """A run began before this one and never finished, which is what the deadline leaves."""
    try:
        return (last() or {}).get("started") is not None
    except ValueError:
        return False


def cut_unfinished(conn=None) -> None:
    from harness import cuts
    cuts.cut("watchdog_wake_deadline", "a watchdog run began and did not finish", value=WAKE_DEADLINE_S, kept=0, dropped=1, conn=conn)


def note_unfinished(conn=None) -> bool:
    """Record an unfinished earlier run as the deadline knob's cut."""
    if not unfinished():
        return False
    cut_unfinished(conn)
    return True


def stale_since(now: float, got: dict | None = None) -> float | None:
    """When the last completed run was, once it is STALE_S old; None when fresh or none was ever recorded."""
    got = last() if got is None else got
    at = (got or {}).get("at")
    return at if at is not None and now - at >= STALE_S else None


def _ago(s: float) -> str:
    return f"{s / 60:.0f} min" if s < 7200 else f"{s / 3600:.1f} h"


def line(now: float, got: dict | None = None) -> str:
    got = last() if got is None else got
    if not got or (got.get("at") is None and got.get("started") is None):
        return "watchdog: no completed run recorded"
    at, began = got.get("at"), got.get("started")
    words = "no run has completed" if at is None else f"last completed run {_ago(now - at)} ago"
    if at is not None and now - at >= STALE_S:
        words += f", STALE (over {_ago(STALE_S)})"
    if began is not None:
        words += f"; a run began {_ago(now - began)} ago (pid {got.get('pid')}) and has not finished"
    return f"watchdog: {words}"


@contextlib.contextmanager
def deadline():
    """Bound the run: at WAKE_DEADLINE_S every thread's stack goes to stderr and the process exits, whatever syscall holds it."""
    out = sys.__stderr__
    try:
        out.fileno()
    except (AttributeError, ValueError, OSError):
        out = None  # no real stderr to dump to: the run goes unbounded rather than fail to start
    if out is not None:
        faulthandler.dump_traceback_later(WAKE_DEADLINE_S, exit=True, file=out)
    try:
        yield
    finally:
        if out is not None:
            faulthandler.cancel_dump_traceback_later()
