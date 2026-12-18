"""Read fseventsd's resident memory without root, record each reading with its time, and grade it OK, WARN or RUNAWAY (#2477)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


PS_TIMEOUT_S = 5.0

NAME = "fseventsd.jsonl"
DAEMON = "fseventsd"
OK, WARN, RUNAWAY = "ok", "warn", "runaway"
MIB = 1024 ** 2
#: Resident bytes under which fseventsd is at its usual size; the line says "elevated" above it, no verdict changes. #2477.
OK_BYTES = 100 * MIB
#: Resident bytes from which a reading is WARN; a short rise that drains by itself is not a signal below it. #2477.
WARN_BYTES = 1024 * MIB
#: Resident bytes from which a reading is RUNAWAY and Needs-you names it. #2477.
RUNAWAY_BYTES = 4096 * MIB
#: Seconds between two recorded readings; a nearer wake records none. #2477.
MIN_GAP_S = 240.0
#: Seconds of readings kept for the growth rate. #2477.
HISTORY_S = 7 * 86400.0
#: Seconds past which the newest reading no longer says what the daemon is doing now. #2477.
FRESH_S = 1800.0
#: Seconds of readings the growth rate spans. #2477.
RATE_WINDOW_S = 6 * 3600.0


def path() -> Path:
    from harness import paths
    return paths.home() / "serving" / NAME


def grade(rss_bytes: int) -> str:
    """OK below WARN_BYTES, WARN from it, RUNAWAY from RUNAWAY_BYTES."""
    level = OK
    if rss_bytes >= WARN_BYTES:
        level = WARN
    if rss_bytes >= RUNAWAY_BYTES:
        level = RUNAWAY
    return level


def parse_ps(text: str) -> tuple[int, int] | None:
    """(pid, rss bytes) of the first fseventsd in `ps -axo pid=,rss=,comm=` output; None when none runs."""
    for ln in text.splitlines():
        parts = ln.split(None, 2)
        if len(parts) == 3 and parts[2].strip().rsplit("/", 1)[-1] == DAEMON and parts[0].isdigit() and parts[1].isdigit():
            return int(parts[0]), int(parts[1]) * 1024
    return None


def measure(now: float | None = None) -> dict | None:
    """One reading from ps, which needs no root; None when no fseventsd runs, an error when ps fails."""
    from harness import cuts
    with cuts.timeout("fseventsd_ps", "ps for fseventsd"):
        out = subprocess.run(["ps", "-axo", "pid=,rss=,comm="], capture_output=True, text=True, timeout=PS_TIMEOUT_S,
                             stdin=subprocess.DEVNULL, check=True).stdout
    got = parse_ps(out)
    return None if got is None else {"at": time.time() if now is None else now, "pid": got[0], "rss_bytes": got[1]}


def readings(since: float = 0.0, file: Path | None = None) -> list[dict]:
    """The recorded readings since `since`, oldest first; [] only when no file exists. A line that does not parse is skipped, but a file with lines and none readable raises, so a corrupt record never reads as a quiet history."""
    try:
        text = (file or path()).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    out, lines = [], [ln for ln in text.splitlines() if ln.strip()]
    for ln in lines:
        try:
            r = json.loads(ln)
            out.append({"at": float(r["at"]), "pid": int(r["pid"]), "rss_bytes": int(r["rss_bytes"])})
        except (ValueError, KeyError, TypeError):
            continue
    if lines and not out:
        raise ValueError(f"{file or path()} holds {len(lines)} line(s) and none is a reading")
    return [r for r in out if r["at"] >= since]


def record(reading: dict, file: Path | None = None) -> bool:
    """Append `reading` unless the last one is within MIN_GAP_S; the file keeps HISTORY_S. True when it was written."""
    file = file or path()
    try:
        kept = readings(reading["at"] - HISTORY_S, file)
    except ValueError:
        kept = []
    if kept and reading["at"] - kept[-1]["at"] < MIN_GAP_S:
        return False
    kept.append(reading)
    file.parent.mkdir(parents=True, exist_ok=True)
    from harness import atomic_file
    tmp = file.with_name(f".{NAME}.{os.getpid()}.tmp")
    tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in kept), encoding="utf-8")
    atomic_file.replace(tmp, file)
    return True


def rate_per_hour(rows: list[dict]) -> float | None:
    """Bytes per hour between the oldest and newest reading of the newest pid within RATE_WINDOW_S; None with fewer than two."""
    if not rows:
        return None
    last = rows[-1]
    same = [r for r in rows if r["pid"] == last["pid"] and r["at"] >= last["at"] - RATE_WINDOW_S]
    if len(same) < 2 or same[-1]["at"] <= same[0]["at"]:
        return None
    return (same[-1]["rss_bytes"] - same[0]["rss_bytes"]) / ((same[-1]["at"] - same[0]["at"]) / 3600.0)


def runaway_since(rows: list[dict]) -> float | None:
    """When the newest run of RUNAWAY readings of one pid began; None when the newest reading is not RUNAWAY."""
    since = None
    for r in reversed(rows):
        if grade(r["rss_bytes"]) != RUNAWAY or (since is not None and r["pid"] != rows[-1]["pid"]):
            break
        since = r["at"]
    return since


def _gib(n: float) -> str:
    return f"{n / 1024 ** 3:.1f} GiB"


def _mib(n: float) -> str:
    return f"{n / MIB:.0f} MiB"


def line(rows: list[dict], now: float) -> str:
    """One line for `soh serving`: the newest reading, its grade, its age and its growth."""
    if not rows:
        return "fseventsd: no reading recorded; the watchdog records one every wake on the serving host"
    last = rows[-1]
    level = grade(last["rss_bytes"])
    size = _gib(last["rss_bytes"]) if last["rss_bytes"] >= 1024 ** 3 else _mib(last["rss_bytes"])
    rate = rate_per_hour(rows)
    grew = "" if rate is None else f", {'+' if rate >= 0 else '-'}{_mib(abs(rate))}/h over {len([r for r in rows if r['pid'] == last['pid'] and r['at'] >= last['at'] - RATE_WINDOW_S])} readings"
    age = max(now - last["at"], 0.0)
    tag = level.upper() if level != OK else ("ok, elevated" if last["rss_bytes"] >= OK_BYTES else "ok")
    stale = f" (stale: read {age / 60:.0f} min ago)" if age > FRESH_S else f" (read {age / 60:.0f} min ago)"
    return f"fseventsd: {tag}: pid {last['pid']} at {size}{grew}{stale}"


def tick(now: float | None = None, *, act: bool = True) -> list[str]:
    """One watchdog wake: record the reading. The lines to say; a daemon that cannot be read is said, not raised."""
    now = time.time() if now is None else now
    if sys.platform != "darwin":
        return []
    try:
        got = measure(now)
        if got is None:
            return ["fseventsd: not running"]
        if act:
            record(got)
        rows = readings(now - HISTORY_S) if act else [got]
    except Exception as exc:  # noqa: BLE001 - an unreadable daemon must not stop the wake
        return [f"fseventsd: failed ({exc})"]
    return [line(rows, now)] if grade(got["rss_bytes"]) != OK else []


RESTARTS_NAME = "fseventsd-restarts.jsonl"
RESTARTED, FAILED, REFUSED = "restarted", "failed", "refused"
SESSIONS_NOTE = "running Claude Code sessions lose file watching until restarted (claude-code#98769)"


def restarts_path() -> Path:
    from harness import paths
    return paths.home() / "serving" / RESTARTS_NAME


def restarts(since: float = 0.0, file: Path | None = None) -> list[dict]:
    """The restarter's action log since `since`, oldest first; [] only when no file exists. A line that is not an action is skipped, but a file with lines and none readable raises. #2479."""
    try:
        text = (file or restarts_path()).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    out, lines = [], [ln for ln in text.splitlines() if ln.strip()]
    for ln in lines:
        try:
            r = json.loads(ln)
            if r["outcome"] in (RESTARTED, FAILED, REFUSED):
                out.append({**r, "at": float(r["at"]), "old_pid": int(r["old_pid"]), "old_bytes": int(r["old_bytes"])})
        except (ValueError, KeyError, TypeError):
            continue
    if lines and not out:
        raise ValueError(f"{file or restarts_path()} holds {len(lines)} line(s) and none is a restart action")
    return [r for r in out if r["at"] >= since]


def restart_failure(acts: list[dict], rows: list[dict]) -> dict | None:
    """The newest action when it is a failed or refused restart no later reading below RUNAWAY has cleared; None otherwise."""
    if not acts or acts[-1]["outcome"] == RESTARTED:
        return None
    last = acts[-1]
    return None if any(r["at"] > last["at"] and grade(r["rss_bytes"]) != RUNAWAY for r in rows) else last


def restart_line(acts: list[dict], now: float) -> str:
    """One line for the newest restart action: when, from how much, which pids, where the evidence is, and the side effect."""
    if not acts:
        return ""
    a = acts[-1]
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(a["at"]))
    ago = f"{max(now - a['at'], 0.0) / 60:.0f} min ago"
    where = f"; evidence in {a['evidence_dir']}" if a.get("evidence_dir") else "; no evidence saved"
    if a["outcome"] == RESTARTED:
        return (f"fseventsd: restarted at {when} ({ago}) from {_gib(a['old_bytes'])}, pid {a['old_pid']} to {a.get('new_pid')}{where}; "
                f"{SESSIONS_NOTE}")
    verb = "refused to restart" if a["outcome"] == REFUSED else "restart FAILED"
    return f"fseventsd: {verb} at {when} ({ago}) at {_gib(a['old_bytes'])}, pid {a['old_pid']}: {a.get('reason') or 'no reason recorded'}{where}"
