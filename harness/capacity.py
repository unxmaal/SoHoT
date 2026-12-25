"""Serving writes capacity.json, the leftover memory evals admit against; evals read it behind the capacity_source knob (#2322) (#2415)."""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

from harness import atomic_file, interactive, memory, paths

NAME = "capacity.json"
STARVED_NAME = "capacity-starved.json"
SCHEMA = 1
IN_PROCESS, FILE = "in_process", "file"
#: Where evals read the memory serving leaves them: "file" (capacity.json) or "in_process" (interactive.reserved_bytes); a serving home always reads its own plan. #2415, #2538.
CAPACITY_SOURCE = FILE
#: Seconds past which capacity.json counts as missing and leftover is 0. #2415.
STALE_S = 600.0
#: Seconds the eval side may have no usable leftover before Needs-you names it. #2415.
STARVE_ALERT_S = 10800.0


@dataclass(frozen=True)
class Reading:
    """What the eval side learns from capacity.json: `leftover_bytes` is 0 whenever `usable` is False."""
    leftover_bytes: int
    usable: bool
    why: str
    age_s: float | None = None
    release: str = ""


def _gib() -> int:
    return 1024 ** 3


def path() -> Path:
    return interactive.plan_path().with_name(NAME)


def _release() -> str:
    return Path(__file__).resolve().parents[1].name


def freed_stems() -> dict[str, int]:
    """stem -> bytes of the pinned stems serving_hold unloaded and has not reloaded, each counted once and window-aware. #2536."""
    from harness import serving_hold
    gone = serving_hold.released_at()
    if not gone:
        return {}
    counted = interactive.window_kept() if interactive.windowed() else None
    return {e["stem"]: int(e.get("bytes") or 0) for e in (interactive.read().get("lanes") or {}).values()
            if e.get("stem") in gone and (counted is None or e["stem"] in counted)}


def held_bytes() -> int:
    """What serving still holds: interactive.reserved_bytes() less the stems serving_hold unloaded and has not reloaded. #2532."""
    held = interactive.reserved_bytes()
    return max(held - sum(freed_stems().values()), 0) if held else held


def snapshot(now: float | None = None) -> dict:
    """What serving holds and leaves over now, from the same facts interactive.reserved_bytes and memory.ceiling_gb read."""
    from harness import serving_hold
    now = time.time() if now is None else now
    lanes = interactive.read().get("lanes") or {}
    stems = sorted({e["stem"] for e in lanes.values() if e.get("stem")})
    off = serving_hold.released_at()
    released = sorted(x for x in stems if x in off or interactive.released(x))
    held = held_bytes()
    ceiling = int(round(memory.ceiling_gb() * _gib()))
    return {"schema": SCHEMA, "written_at": now, "release": _release(), "pinned": stems,
            "released": released, "hour_held": sorted(serving_hold.hour_held(now) & set(stems)),
            "held_bytes": held, "ceiling_bytes": ceiling, "leftover_bytes": max(ceiling - held, 0)}


def write(now: float | None = None) -> dict:
    """Write capacity.json beside the interactive plan in one rename; returns the record."""
    record = snapshot(now)
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{NAME}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
    atomic_file.replace(tmp, target)
    return record


def _record() -> tuple[dict | None, str]:
    """The file's record and '', or None and why it cannot be had: missing, unreadable or malformed."""
    try:
        got = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, f"{path()} is missing: serving has not written it"
    except (OSError, ValueError) as exc:
        return None, f"{path()} could not be read ({exc})"
    try:
        float(got["written_at"]), int(got["leftover_bytes"])
    except (KeyError, TypeError, ValueError):
        return None, f"{path()} is malformed"
    return got, ""


def read(now: float | None = None) -> Reading:
    """The leftover the file says; missing, unreadable, malformed or older than STALE_S is 0 and says why."""
    now = time.time() if now is None else now
    got, why = _record()
    if got is None:
        return Reading(0, False, why)
    at, left = float(got["written_at"]), int(got["leftover_bytes"])
    age = now - at
    release = str(got.get("release") or "")
    if age > STALE_S:
        return Reading(0, False, f"{path()} was written {age:.0f} s ago, past {STALE_S:.0f} s: serving has stopped writing it",
                       age, release)
    return Reading(max(left, 0), True, f"{left / _gib():.1f} GiB left over by serving, written {max(age, 0):.0f} s ago", age, release)


def from_file() -> bool:
    """Whether this home admits against capacity.json: an eval home does, a serving home is the writer and reads its own plan. #2538."""
    return CAPACITY_SOURCE == FILE and paths.role() != paths.SERVING


def pinned_gb(now: float | None = None) -> float:
    """GiB serving holds, as evals count it: the interactive plan's in process, else the ceiling less capacity.json's leftover."""
    if not from_file():
        return held_bytes() / _gib()
    ceiling = memory.ceiling_gb()
    return max(ceiling - read(now).leftover_bytes / _gib(), 0.0) if ceiling > 0 else 0.0


def standing_pinned_gb() -> float:
    """GiB serving holds as a standing fact: the last record's, however old, else the interactive plan's. Never the 0-free a stale file reads as. #2538."""
    if not from_file():
        return held_bytes() / _gib()
    got, _ = _record()
    ceiling = memory.ceiling_gb()
    if got is None:
        return held_bytes() / _gib()
    return max(ceiling - int(got["leftover_bytes"]) / _gib(), 0.0) if ceiling > 0 else 0.0


def standing_pinned_bytes() -> int:
    """standing_pinned_gb in bytes: what eval-side planning and display count as held beside a load. #2538."""
    return int(round(standing_pinned_gb() * _gib()))


def gate(now: float | None = None) -> str:
    """Why the contention gate holds a GPU job on capacity: '' unless the file is the source and has no usable leftover."""
    if not from_file():
        return ""
    got = read(now)
    return "" if got.usable and got.leftover_bytes > 0 else f"serving capacity unavailable: {got.why}"


def _starved_path() -> Path:
    return paths.home() / STARVED_NAME


def starved_since() -> float | None:
    """When the starvation clock started; None when none runs, an error when the mark cannot be read."""
    try:
        text = _starved_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    return float(json.loads(text)["since"])


def _set_mark(now: float) -> None:
    _starved_path().parent.mkdir(parents=True, exist_ok=True)
    tmp = _starved_path().with_name(f".{STARVED_NAME}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"since": now}), encoding="utf-8")
    atomic_file.replace(tmp, _starved_path())


def note_starvation(now: float) -> float | None:
    """Start or clear the eval side's starvation clock: set while the file is the source and gives no leftover. A mark that cannot be read is removed and raised, so the next wake starts it afresh."""
    blocked = bool(gate(now))
    try:
        since = starved_since()
    except (OSError, ValueError, KeyError, TypeError):
        _starved_path().unlink(missing_ok=True)
        raise
    if not blocked:
        _starved_path().unlink(missing_ok=True)
        return None
    if since is None:
        _set_mark(now)
        return now
    return since


def tick(now: float | None = None, *, act: bool = True) -> list[str]:
    """One watchdog wake: serving rewrites capacity.json, and the eval side times its starvation. The lines to say."""
    now = time.time() if now is None else now
    out = []
    try:
        if act:
            write(now)
        since = note_starvation(now) if act else starved_since()
    except Exception as exc:  # noqa: BLE001 - a capacity file that fails to write leaves evals on what they read before, and says so
        return [f"capacity: failed ({exc})"]
    if since is not None:
        out.append(f"capacity: evals have had no leftover from serving for {now - since:.0f} s ({gate(now)})")
    return out
