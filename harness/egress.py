"""A rolling 24 h and 30 d cap on what SoHoT downloads from Hugging Face, and the day's stop when HF warns or throttles (#2245)."""
from __future__ import annotations

import json
import logging
import re
import time
import warnings
from contextlib import contextmanager
from typing import NamedTuple

GIB = float(1 << 30)
DAY_S = 86400.0
MONTH_S = 30 * DAY_S
#: The most any 24 h window may download: 2.5x the busiest day before the 2026-11-21 spike (203 GiB). #2245.
DAY_CAP_BYTES = 512 * (1 << 30)
#: The most any 30 d window may download: 38% of the 21267 GiB the 30 d before 2026-12-01 took. #2245.
MONTH_CAP_BYTES = 8192 * (1 << 30)
#: A window this full raises a Needs-you line.
ALERT_AT = 0.8
FILE = "egress-stop.json"
#: What a stop says and when it lifts.
STOPPED = "Hugging Face warned of its egress quota or throttled a download"
#: HF's quota warning, however it is worded: egress or bandwidth against a quota or limit, throttled or blocked at it.
QUOTA = re.compile(r"(egress|bandwidth)\b[^\n]{0,100}\b(quota|limit)|\bquota\b[^\n]{0,100}\b(egress|bandwidth|30[- ]day)"
                   r"|30[- ]day[^\n]{0,100}\b(egress|bandwidth|quota)|will be (throttled|blocked)|too many requests", re.I)
#: A 429 or 403 in the words huggingface_hub and requests give it.
STATUS = re.compile(r"\b(429|403)\b[^\n]{0,60}(client error|forbidden|too many|rate|quota)|\b(http|status)[ :]{0,3}(429|403)\b", re.I)
#: A 403 on a gated or private repo is about the person's access, not about throttling.
ACCESS = re.compile(r"gated|restricted|request access|accept the|authenticat|private repo|not authorized|token", re.I)


class Hold(NamedTuple):
    why: str
    #: The knob a larger cap lifts it by; "" for the day's stop, which lifts at midnight.
    limit: str
    cap_gib: float


class Held(RuntimeError):
    """A download refused before it began: over a cap, or stopped for the day."""

    def __init__(self, hold: Hold):
        super().__init__(hold.why)
        self.hold = hold


def path():
    from harness import paths
    return paths.home() / FILE


def _day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now))


def stopped(now: float | None = None) -> str:
    """Why fetching is stopped for today, "" when it is not: the stop lifts at local midnight."""
    now = time.time() if now is None else now
    try:
        got = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        return "unreadable egress stop file"
    if not isinstance(got, dict) or got.get("day") != _day(now):
        return ""
    return f"{got.get('why') or STOPPED} (stopped {time.strftime('%H:%M', time.localtime(float(got.get('at') or now)))}, fetching resumes tomorrow)"


def stop(why: str, now: float | None = None) -> None:
    """Stop fetching for the rest of today."""
    now = time.time() if now is None else now
    to = path()
    to.parent.mkdir(parents=True, exist_ok=True)
    to.write_text(json.dumps({"day": _day(now), "why": why[:300], "at": now}), encoding="utf-8")


def detect(text: str) -> str:
    """The words of HF's quota warning or of a 429/403 throttle in `text`, "" when there are none."""
    quota = QUOTA.search(text or "")
    if quota:
        return quota.group(0)[:120]
    status = STATUS.search(text or "")
    if status and not ACCESS.search(text):
        return status.group(0)[:120]
    return ""


def spent(conn, window_s: float, now: float | None = None) -> int:
    """Bytes downloaded in the last `window_s`, from the store's download rows of every machine."""
    now = time.time() if now is None else now
    row = conn.execute("SELECT COALESCE(SUM(bytes), 0) AS n FROM downloads WHERE bytes > 0 AND started_at >= ?",
                       (now - window_s,)).fetchone()
    return int(row["n"] or 0)


def windows(conn, now: float | None = None) -> list[dict]:
    """The 24 h and 30 d windows: {"name", "limit", "used", "cap"} in bytes."""
    return [{"name": name, "limit": limit, "used": spent(conn, secs, now), "cap": int(cap)}
            for name, limit, secs, cap in (("24 h", "egress_day", DAY_S, DAY_CAP_BYTES), ("30 d", "egress_month", MONTH_S, MONTH_CAP_BYTES))]


def refusal(conn, size: int = 0, now: float | None = None) -> Hold | None:
    """Why `size` more bytes may not be downloaded now, None when they may: the day's stop, or a window they would overfill."""
    why = stopped(now)
    if why:
        return Hold(why, "", 0.0)
    for w in windows(conn, now):
        if w["used"] + max(size, 0) > w["cap"]:
            return Hold(f"{w['used'] / GIB:.0f} GiB of the {w['cap'] / GIB:.0f} GiB {w['name']} download cap used"
                        + (f", {size / GIB:.1f} GiB more would pass it" if size > 0 else "")
                        + "; it waits for the window to roll", w["limit"] + "_gib", w["cap"] / GIB)
    return None


def status(conn, now: float | None = None) -> dict:
    """What the status page shows: each window's used and cap in GiB, the day's stop, and whether either is at the alert line."""
    now = time.time() if now is None else now
    rows = [{"name": w["name"], "used": round(w["used"] / GIB, 1), "cap": round(w["cap"] / GIB, 1),
             "pct": round(100.0 * w["used"] / w["cap"]) if w["cap"] else 0, "alert": w["used"] >= ALERT_AT * w["cap"]}
            for w in windows(conn, now)]
    return {"windows": rows, "stopped": stopped(now), "alert": any(r["alert"] for r in rows)}


class _Heard(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.said: list[str] = []

    def emit(self, record):
        self.said.append(record.getMessage())


def _said(exc: BaseException) -> str:
    code = getattr(getattr(exc, "response", None), "status_code", None)
    return f"{exc} HTTP {code}" if code else str(exc)


@contextmanager
def watching(conn, repo: str, size: int = 0, now: float | None = None):
    """Around one download: refuse it over a cap or in the day's stop, and stop the day on HF's warning or throttle in what it says or raises."""
    hold = refusal(conn, size, now)
    if hold:
        raise Held(hold)
    heard, log = _Heard(), logging.getLogger("huggingface_hub")
    log.addHandler(heard)

    def check(text: str) -> None:
        hit = detect(text)
        if hit:
            stop(f"{repo}: {hit}", now)

    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                yield
            except BaseException as exc:
                check(_said(exc))
                raise
            finally:
                for text in [*heard.said, *(str(w.message) for w in caught)]:
                    check(text)
    finally:
        log.removeHandler(heard)
