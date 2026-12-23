"""Free space as macOS will grant it to an important write, df's number as the fallback and the floor under it (#2575)."""
from __future__ import annotations

import io
import shutil
import subprocess
import sys
import time
from pathlib import Path

GIB = 1024 ** 3
SWIFT = "/usr/bin/swift"
#: Seconds the swift read of the volume's important-usage capacity may take. #2575.
SWIFT_TIMEOUT_S = 20.0
#: Seconds a reading of one path is reused, so a loop over a queue does not start swift per row. #2575.
REUSE_S = 5.0
#: Free GiB per df under which macOS's purgeable space is not counted: a 26 GiB write left 4.2 GiB free with the purge not yet run. #2575.
PURGEABLE_FLOOR_GIB = 10
_SOURCE = """import Foundation
let u = URL(fileURLWithPath: CommandLine.arguments[1])
let v = try u.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
print(v.volumeAvailableCapacityForImportantUsage ?? -1)
"""
_seen: dict[str, tuple[float, int | None, bool]] = {}


class Unreadable(Exception):
    """macOS's reading was asked for and could not be had, which is not the same as there being none to ask for."""


def _anchor(path: str | Path) -> Path:
    target = Path(path)
    while not target.exists() and target != target.parent:
        target = target.parent
    return target


def important_bytes(path: str | Path, run=None, platform: str | None = None) -> int | None:
    """Bytes macOS will grant an important write on `path`'s volume, purgeable space included; None off macOS, Unreadable when swift fails. #2575."""
    if (sys.platform if platform is None else platform) != "darwin":
        return None
    try:
        out = (run or subprocess.run)([SWIFT, "-", str(path)], input=_SOURCE, capture_output=True, text=True,
                                      timeout=SWIFT_TIMEOUT_S)
        value = int(out.stdout.split()[0]) if out.returncode == 0 and out.stdout.split() else -1
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise Unreadable(f"swift read of {path}: {e}") from e
    if value < 0:
        raise Unreadable(f"swift read of {path} gave no capacity")
    return value


def _purgeable(anchor: Path, df: int, clock=time.monotonic) -> tuple[int | None, bool]:
    """(bytes macOS's reading is over df's, negative when under, or None; whether macOS was asked and could not be read), reused for REUSE_S; df is re-read every time so a write shows at once."""
    key, stamp = str(anchor), clock()
    if key not in _seen or stamp - _seen[key][0] >= REUSE_S:
        try:
            important = important_bytes(anchor)
        except Unreadable:
            _seen[key] = (stamp, None, True)
        else:
            _seen[key] = (stamp, None if important is None else important - df, False)
    return _seen[key][1], _seen[key][2]


def reading(path: str | Path) -> dict:
    """df and macOS's important-usage free bytes for `path`'s volume (None when none), "unread" when macOS was asked and failed, and "free", what a floor judges.

    A floor halts only when both readings are under it, so "free" is the larger; under the hard floor df alone counts. #2575, #2577.
    """
    anchor = _anchor(path)
    df = shutil.disk_usage(anchor).free
    if df < PURGEABLE_FLOOR_GIB * GIB:
        return {"df": df, "important": None, "unread": False, "free": df, "source": "df"}
    purgeable, unread = _purgeable(anchor, df)
    important = None if purgeable is None else df + purgeable
    more = max(purgeable or 0, 0)
    return {"df": df, "important": important, "unread": unread, "free": df + more, "source": "important" if more else "df"}


def free_bytes(path: str | Path) -> int:
    """Free bytes on `path`'s volume that a floor judges: under it only when df and macOS's reading both are. #2575."""
    return reading(path)["free"]


def free_gib(path: str | Path) -> float:
    return round(free_bytes(path) / GIB, 1)


def says(path: str | Path) -> str:
    """Both readings in words, or df's alone and why there is no second."""
    got = reading(path)
    if got["unread"]:
        return f"{got['df'] / GIB:.1f} GiB free by df, macOS important-usage reading failed"
    if got["important"] is None:
        return f"{got['df'] / GIB:.1f} GiB free by df, no second reading"
    return f"{got['df'] / GIB:.1f} GiB free by df, {got['important'] / GIB:.1f} GiB by macOS important-usage"


def disagreement(path: str | Path, floor_gib: float) -> str:
    """A line naming both readings when exactly one is under the floor, so nothing halts on it; else ''. #2577."""
    got = reading(path)
    if got["important"] is None or (got["df"] < floor_gib * GIB) == (got["important"] < floor_gib * GIB):
        return ""
    return f"df and macOS disagree about the {floor_gib:g} GiB floor ({says(path)}); not halting on one reading"


def verdict(path: str | Path, alert_gib: float, pause_gib: float) -> tuple[int, str]:
    """(monit status, line): 2 when both readings are under the pause floor, 1 when either is under the alert floor, else 0. #2575, #2577."""
    got = reading(path)
    free, said = got["free"] / GIB, says(path)
    if got["important"] is None and got["df"] < PURGEABLE_FLOOR_GIB * GIB and free < pause_gib:
        from harness import cuts
        cuts.cut("disk_purgeable_floor", f"under {PURGEABLE_FLOOR_GIB} GiB by df: purgeable space not counted", kept=0, dropped=1)
    if free < pause_gib:
        return 2, f"space free < {pause_gib:g} GB: {said}"
    split = disagreement(path, pause_gib) or disagreement(path, alert_gib)
    if split:
        return 1, split
    return (1, f"space free < {alert_gib:g} GB: {said}") if free < alert_gib else (0, f"space free: {said}")


#: The disk gates and the two readings each judges; a platform without the second keeps df and says so. #2577.
GATES = {
    "monit disk pause": "monit-disk.sh via verdict()",
    "disk pause lift": "queue_hold._gone via free_gib()",
    "client job floor": "disk_clients via queue_hold.free_gib()",
    "fetch disk floor": "fetching.no_room via free_bytes()",
    "weights root floor": "env._refusal via free_gb()",
    "volume speed test room": "volume.speed via _free()",
}


def census(platform: str | None = None) -> dict:
    """Every disk gate with its second reading on this platform, or df alone with the reason. #2577."""
    second = (sys.platform if platform is None else platform) == "darwin"
    why = "macOS important-usage capacity" if second else "no second reading off macOS: df alone halts"
    return {gate: {"reader": reader, "second": why, "two_readings": second} for gate, reader in GATES.items()}


def main(argv: list[str] | None = None) -> int:
    from harness import env
    env.guard(stream=io.StringIO())
    args = sys.argv[1:] if argv is None else argv
    code, line = verdict(args[0], float(args[1]), float(args[2]))
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
