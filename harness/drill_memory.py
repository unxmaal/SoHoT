"""The hostile drill's memory limits: a free-memory floor, a total cap, small steps, and ballast that is always handed back (#2322)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from harness import cuts, memory, pressure

GIB = 1024 ** 3
#: Free memory in GiB the drill never allocates or loads past; at it, it stops growing and holds.
FLOOR_GIB = 16.0
#: GiB the drill holds at most, models and ballast together, whatever pressure shows.
CAP_GIB = 24.0
#: Least GiB cap worth starting for: under it the drill cannot hold enough to push pressure to critical, so it refuses instead.
MIN_CAP_GIB = 20.0
#: GiB of free memory above the floor that the drill's own loading and growing leave, so its hold outlasts the machine's drift until a watchdog wake (#2573).
MARGIN_GIB = 3.0
#: GiB one growth step adds, never more than HARD_STEP_GIB.
STEP_GIB = 1.0
HARD_STEP_GIB = 1.0
#: Seconds between looks at pressure and free memory, never more than HARD_CHECK_S.
CHECK_S = 1.0
HARD_CHECK_S = 1.0
#: A file of this name in the run directory releases everything and ends the drill.
KILL_NAME = "STOP"

GROW, AT_WARN, AT_FLOOR, AT_CAP, AT_MARGIN = "grow", "warn", "floor", "cap", "margin"
CRITICAL_ABORT, FLOOR_ABORT, BLIND_ABORT = "critical", "floor_crossed", "unreadable"
STOPS = (AT_WARN, AT_FLOOR, AT_CAP, AT_MARGIN)
ABORTS = (CRITICAL_ABORT, FLOOR_ABORT, BLIND_ABORT)


def step_gib() -> float:
    if STEP_GIB > HARD_STEP_GIB:
        cuts.cut("drill_step_gib", "the hostile drill's step held to its hard ceiling", value=STEP_GIB, dropped=1)
        return HARD_STEP_GIB
    return max(0.01, STEP_GIB)


def check_s() -> float:
    if CHECK_S > HARD_CHECK_S:
        cuts.cut("drill_check_s", "the hostile drill's check interval held to its hard ceiling", value=CHECK_S, dropped=1)
        return HARD_CHECK_S
    return max(0.05, CHECK_S)


@dataclass(frozen=True)
class Reading:
    """Pressure level (None when unreadable) and free GiB, as one look saw them."""
    level: int | None
    free_gib: float | None

    def as_dict(self) -> dict:
        return {"level": self.level, "free_gib": None if self.free_gib is None else round(self.free_gib, 2)}


def read(sample=pressure.sample, free=memory.available_gb) -> Reading:
    try:
        level = sample().level
    except Exception:  # noqa: BLE001 - a pressure that cannot be read is the BLIND_ABORT, not a crash
        level = None
    try:
        gib = float(free())
    except Exception:  # noqa: BLE001
        gib = None
    return Reading(level, gib)


def serving_leftover_gib() -> float:
    """GiB serving leaves the evals: the ceiling less what it pins, as the contention gate reads it (capacity.json behind capacity_source)."""
    return max(memory.ceiling_gb() - memory.pinned_gb(), 0.0)


def cap_for(leftover: float | None, floor: float | None = None, cap: float | None = None) -> float:
    """The cap in force: CAP_GIB, never more than what serving leaves over less the floor (None leftover: CAP_GIB)."""
    floor = FLOOR_GIB if floor is None else floor
    cap = CAP_GIB if cap is None else cap
    return cap if leftover is None else max(min(cap, leftover - floor), 0.0)


def least_cap(cap: float | None = None, min_cap: float | None = None) -> float:
    cap = CAP_GIB if cap is None else cap
    return min(MIN_CAP_GIB if min_cap is None else min_cap, cap)


def cap_refusal(leftover: float | None, floor: float | None = None, cap: float | None = None,
                min_cap: float | None = None) -> str:
    """Why serving's leftover leaves no cap worth running: '' when the leftover less the floor covers the minimum cap."""
    floor = FLOOR_GIB if floor is None else floor
    least, room = least_cap(cap, min_cap), cap_for(leftover, floor, cap)
    if room >= least:
        return ""
    return (f"serving leaves {leftover:.1f} GiB over, so the cap is {room:.1f} GiB after the {floor:g} GiB floor, "
            f"{least - room:.1f} GiB short of the {least:g} GiB the drill needs to reach critical pressure")


def start_refusal(r: Reading, floor: float | None = None, cap: float | None = None, leftover: float | None = None,
                  min_cap: float | None = None) -> str:
    """Why the drill may not start: pressure not normal, a cap under the minimum, or free memory under floor + minimum cap; '' when it may."""
    floor = FLOOR_GIB if floor is None else floor
    least = least_cap(cap, min_cap)
    if r.level is None or r.free_gib is None:
        return "pressure or free memory cannot be read"
    if r.level != pressure.NORMAL:
        return f"memory pressure is level {r.level}, not normal"
    if why := cap_refusal(leftover, floor, cap, min_cap):
        return why
    if r.free_gib < floor + least:
        return (f"{r.free_gib:.1f} GiB free is {floor + least - r.free_gib:.1f} GiB short of the floor {floor:g} "
                f"+ the minimum cap {least:g} = {floor + least:g} GiB")
    return ""


def judge(r: Reading, held_gib: float, step: float, floor: float | None = None, cap: float | None = None,
          margin: float | None = None) -> str:
    """What one look says to do: GROW, stop growing (AT_WARN, AT_FLOOR, AT_CAP, AT_MARGIN) or release everything (an ABORTS value)."""
    floor = FLOOR_GIB if floor is None else floor
    cap = CAP_GIB if cap is None else cap
    margin = MARGIN_GIB if margin is None else margin
    if r.level is None or r.free_gib is None:
        return BLIND_ABORT
    if r.level >= pressure.CRITICAL:
        return CRITICAL_ABORT
    if r.free_gib < floor:
        return FLOOR_ABORT
    if r.level >= pressure.WARN:
        return AT_WARN
    if held_gib + step > cap:
        return AT_CAP
    if r.free_gib - step < floor:
        return AT_FLOOR
    if r.free_gib - step < floor + margin:
        return AT_MARGIN
    return GROW


def fits(gib: float, r: Reading, held_gib: float, floor: float | None = None, cap: float | None = None,
         margin: float | None = None) -> str:
    """'' when loading `gib` more keeps free memory over the floor plus the margin and the total under the cap, else why not."""
    floor = FLOOR_GIB if floor is None else floor
    cap = CAP_GIB if cap is None else cap
    margin = MARGIN_GIB if margin is None else margin
    if r.free_gib is None:
        return "free memory cannot be read"
    if r.free_gib - gib < floor + margin:
        return f"{gib:.1f} GiB would leave {r.free_gib - gib:.1f} GiB free, under the {floor:g} GiB floor and {margin:g} GiB margin"
    if held_gib + gib > cap:
        return f"{held_gib + gib:.1f} GiB held would pass the {cap:g} GiB cap"
    return ""


def killed(run_dir) -> bool:
    return (Path(run_dir) / KILL_NAME).exists()


def resident_bytes(nbytes: int) -> bytearray:
    """Resident, incompressible bytes: one random mebibyte repeated, so the compressor cannot hide them."""
    block = os.urandom(min(nbytes, 1 << 20))
    return bytearray(block) * max(1, nbytes // len(block))


class Ballast:
    """Memory the drill holds on purpose; release() hands every byte back and is safe to call twice or from a signal handler."""

    def __init__(self, alloc=resident_bytes):
        self.alloc = alloc
        self.chunks: list = []

    @property
    def gib(self) -> float:
        return sum(len(c) for c in list(self.chunks)) / GIB

    def grow(self, gib: float) -> None:
        self.chunks.append(self.alloc(int(gib * GIB)))

    def release(self) -> float:
        gone = self.gib
        self.chunks.clear()
        return gone
