"""A rolling 24 h cap on what SoHoT downloads from Hugging Face, and the day's stop when HF warns or throttles (#2245); the mirror's own cap, and the per-day, per-candidate ledger (#2483)."""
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
#: The most any 24 h window may download: the owner's choice of 2026-12-01, with no 30 d cap. #2245.
DAY_CAP_BYTES = 150 * (1 << 30)
#: The most the mirror may download in 24 h, counted apart from Hugging Face's. #2483.
MIRROR_DAY_CAP_BYTES = 300 * (1 << 30)
#: downloads.source of a row fetched from the mirror; every other row is Hugging Face's.
MIRROR = "modelscope"
HF = ""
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
    """The words of HF's quota warning or of a throttle in `text`, "" when there are none."""
    quota = QUOTA.search(text or "")
    if quota:
        return quota.group(0)[:120]
    status = STATUS.search(text or "")
    if status and not ACCESS.search(text):
        return status.group(0)[:120]
    return ""


def spent(conn, window_s: float, now: float | None = None, source: str = HF) -> int:
    """Bytes downloaded in the last `window_s` from `source` (Hugging Face, or the mirror), from the store's download rows of every machine."""
    now = time.time() if now is None else now
    # A row with no source is Hugging Face's: every download before the mirror existed.
    test = "= ?" if source == MIRROR else "<> ?"
    row = conn.execute("SELECT COALESCE(SUM(bytes), 0) AS n FROM downloads WHERE bytes > 0 AND started_at >= ? "
                       f"AND COALESCE(source, '') {test}", (now - window_s, MIRROR)).fetchone()
    return int(row["n"] or 0)


def windows(conn, now: float | None = None, source: str = HF) -> list[dict]:
    """The 24 h window of `source`: {"name", "limit", "used", "cap"} in bytes."""
    if source == MIRROR:
        return [{"name": "24 h mirror", "limit": "mirror_day", "used": spent(conn, DAY_S, now, MIRROR), "cap": int(MIRROR_DAY_CAP_BYTES)}]
    return [{"name": "24 h", "limit": "egress_day", "used": spent(conn, DAY_S, now), "cap": int(DAY_CAP_BYTES)}]


def refusal(conn, size: int = 0, now: float | None = None, source: str = HF) -> Hold | None:
    """Why `size` more bytes may not be downloaded now, None when they may: the day's stop (Hugging Face's only), or a window they would overfill."""
    why = stopped(now) if source != MIRROR else ""
    if why:
        return Hold(why, "", 0.0)
    for w in windows(conn, now, source):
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


def ledger(conn, days: int = 14, now: float | None = None) -> dict:
    """What each of the last `days` downloaded from Hugging Face and from the mirror, and per repo its bytes, fetches and refetches. #2483."""
    now = time.time() if now is None else now
    since = now - days * DAY_S
    rows = conn.execute("SELECT repo, source, bytes, started_at, removed_by FROM downloads WHERE bytes > 0 AND repo <> '' "
                        "ORDER BY started_at").fetchall()
    from harness import disk
    per_day: dict[str, dict] = {}
    per_repo: dict[str, dict] = {}
    seen: dict[str, int] = {}
    evicted = []
    for r in rows:
        seen[r["repo"]] = seen.get(r["repo"], 0) + 1
        at = float(r["started_at"] or 0)
        if at < since:
            continue
        side = "mirror" if r["source"] == MIRROR else "hf"
        d = per_day.setdefault(_day(at), {"day": _day(at), "hf": 0, "mirror": 0, "n": 0})
        d[side] += int(r["bytes"])
        d["n"] += 1
        c = per_repo.setdefault(r["repo"], {"repo": r["repo"], "hf": 0, "mirror": 0, "fetches": 0})
        c[side] += int(r["bytes"])
        c["fetches"] += 1
        if r["removed_by"] == disk.EVICTED:
            evicted.append({"repo": r["repo"], "bytes": int(r["bytes"]), "day": _day(at)})
    for c in per_repo.values():
        c["refetches"] = seen[c["repo"]] - 1
    return {"days": days, "per_day": sorted(per_day.values(), key=lambda d: d["day"]),
            "per_repo": sorted(per_repo.values(), key=lambda c: -(c["hf"] + c["mirror"])), "evicted": evicted}


def table(got: dict, top: int = 15) -> str:
    """`ledger` as the lines `soh disk` prints."""
    gib = lambda n: f"{n / GIB:8.1f}"  # noqa: E731
    lines = [f"downloads in the last {got['days']} d, GiB", f"  {'day':10} {'hf':>8} {'mirror':>8}  downloads"]
    lines += [f"  {d['day']:10} {gib(d['hf'])} {gib(d['mirror'])}  {d['n']}" for d in got["per_day"]]
    lines.append(f"by repo, the {top} largest, with refetches (a download of a repo already fetched)")
    lines += [f"  {gib(c['hf'])} hf {gib(c['mirror'])} mirror  {c['fetches']} fetch(es), {c['refetches']} refetch(es)  {c['repo']}"
              for c in got["per_repo"][:top]]
    if got["evicted"]:
        lines.append(f"evicted for room, lowest value first: {len(got['evicted'])}, {sum(e['bytes'] for e in got['evicted']) / GIB:.1f} GiB")
    return "\n".join(lines)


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
def watching(conn, repo: str, size: int = 0, now: float | None = None, source: str = HF):
    """Around one download: refuse it over a cap or in the day's stop, and stop the day on HF's warning or throttle in what it says or raises; a mirror download only the mirror's cap."""
    hold = refusal(conn, size, now, source)
    if hold:
        raise Held(hold)
    if source == MIRROR:
        yield
        return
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
