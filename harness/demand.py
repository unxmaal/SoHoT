"""When real service requests arrive, what the serving reserve holds, and what it costs evals (#2321)."""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict

from harness import paths, purpose, usage

DAY = 86400.0
#: Jobs that run evals, discovery or measurements: what can contend with serving.
EVAL_JOBS = ("discover", "adopt", "reverify", "incumbent-fill")
#: Probe or error rows closer than this are one incident.
GAP_S = 3600.0
GIB = 1024 ** 3
_MONIT = re.compile(r"^\[(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)([+-]\d{4})\] \w+\s*: '?memory_pressure'? status (failed|succeeded)")


def _local(at: float):
    return time.localtime(at)


def _lane(r) -> str:
    return (r["lane"] or usage.lane_of(r["alias"]) or r["alias"] or "(none)").split("@")[0]


def work_rows(conn, since: float, end: float | None = None) -> list[dict]:
    """Gateway rows the owner's work made: purpose work, newest window only."""
    got = usage._rows(conn, None, since, end)
    return [r for r in got if (r.get("purpose") or "") == purpose.WORK]


def by_hour(rows: list[dict]) -> dict:
    """Per hour of day: requests, distinct dates with one; per weekday: requests; per lane: the same."""
    hours = {h: {"n": 0, "dates": set()} for h in range(24)}
    wdays = Counter()
    lanes: dict = defaultdict(lambda: {"n": 0, "slots": set(), "hours": Counter(), "wdays": Counter()})
    for r in rows:
        t = _local(r["at"])
        date = (t.tm_year, t.tm_yday)
        hours[t.tm_hour]["n"] += 1
        hours[t.tm_hour]["dates"].add(date)
        wdays[t.tm_wday] += 1
        lane = lanes[_lane(r)]
        lane["n"] += 1
        lane["slots"].add((date, t.tm_hour))
        lane["hours"][t.tm_hour] += 1
        lane["wdays"][t.tm_wday] += 1
    return {"hours": {h: {"n": v["n"], "days": len(v["dates"])} for h, v in hours.items()},
            "wdays": {d: wdays.get(d, 0) for d in range(7)},
            "lanes": {k: {"n": v["n"], "hours_used": len(v["slots"]), "top_hour": v["hours"].most_common(1)[0][0],
                          "top_wday": v["wdays"].most_common(1)[0][0]} for k, v in lanes.items()}}


def held(plan: dict | None, used: dict, window_h: float) -> list[dict]:
    """Per pinned lane: GiB the interactive server holds, hours of the window it had a work request, GiB-hours held idle."""
    plan = plan or {}
    out = []
    for lane, entry in sorted((plan.get("lanes") or {}).items()):
        gib = float(entry.get("bytes") or 0) / GIB
        hours = used.get(lane, {}).get("hours_used", 0)
        out.append({"lane": lane, "model": entry.get("stem", ""), "gib": gib, "hours_used": hours,
                    "idle_share": 1 - min(hours, window_h) / window_h if window_h else None,
                    "gib_hours_idle": gib * max(window_h - hours, 0)})
    return out


def eval_cost(conn, since: float, now: float) -> dict:
    """Eval-side jobs refused or kept waiting on memory, and the owner's holds, in the window."""
    q = ("SELECT id, requested_by, note, created_at, started_at, finished_at, state FROM jobs "
         "WHERE created_at >= ? AND (note LIKE 'waits for its node%' OR note LIKE 'refused:%' "
         "OR note LIKE 'waits for memory%')")
    got = []
    for r in conn.execute(q, (since,)).fetchall():
        end = r["started_at"] or r["finished_at"] or now
        kind = ("refused: never fits" if r["note"].startswith("refused") else
                "waits for memory" if r["note"].startswith("waits for memory") else
                "waits: memory pressure" if "memory pressure" in r["note"] else "waits: node busy")
        got.append({"id": r["id"], "by": r["requested_by"], "kind": kind, "wait_h": max(end - r["created_at"], 0) / 3600})
    kinds: dict = {}
    for g in got:
        k = kinds.setdefault(g["kind"], {"jobs": 0, "wait_h": 0.0})
        k["jobs"] += 1
        k["wait_h"] += g["wait_h"]
    holds = [{"kind": h["kind"], "said": h["said"], "hours": (min(h["released_at"] or now, now) - max(h["held_at"], since)) / 3600}
             for h in conn.execute("SELECT kind, said, held_at, released_at FROM holds WHERE held_at < ? "
                                   "AND COALESCE(released_at, ?) > ?", (now, now + 1, since)).fetchall()]
    ran = conn.execute("SELECT COUNT(*), COALESCE(SUM(COALESCE(finished_at, ?) - started_at), 0) / 3600.0 FROM jobs "
                       "WHERE started_at >= ? AND (finished_at IS NOT NULL OR state = 'running') AND requested_by IN (%s)" % ",".join("?" * len(EVAL_JOBS)),
                       (now, since, *EVAL_JOBS)).fetchone()
    return {"kinds": kinds, "holds": holds, "eval_jobs": ran[0], "eval_job_hours": ran[1],
            "eval_busy_share": _busy_share(conn, since, now)}


def _busy_share(conn, since: float, now: float) -> float:
    """The share of the window with at least one eval-side job running."""
    spans = sorted((max(r["started_at"], since), min(r["finished_at"] or now, now)) for r in conn.execute(
        "SELECT started_at, finished_at FROM jobs WHERE started_at IS NOT NULL AND started_at < ? "
        "AND (finished_at IS NOT NULL OR state = 'running') AND COALESCE(finished_at, ?) > ? AND requested_by IN (%s)" % ",".join("?" * len(EVAL_JOBS)),
        (now, now + 1, since, *EVAL_JOBS)).fetchall())
    total, end = 0.0, since
    for a, b in spans:
        if b > end:
            total += b - max(a, end)
            end = b
    return total / (now - since) if now > since else 0.0


def pressure_episodes(since: float, lines=None) -> list[dict]:
    """Memory-pressure failed -> succeeded episodes from monit.log: [{start, end}] in epoch seconds."""
    if lines is None:
        p = paths.home() / "logs" / "monit.log"
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines() if p.exists() else []
    out, start = [], None
    for ln in lines:
        m = _MONIT.match(ln)
        if not m:
            continue
        at = time.mktime(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))
        if m.group(3) == "failed" and start is None:
            start = at
        elif m.group(3) == "succeeded" and start is not None:
            if at >= since:
                out.append({"start": start, "end": at})
            start = None
    if start is not None:
        out.append({"start": start, "end": None})
    return [e for e in out if (e["end"] or e["start"]) >= since]


def _evals_during(conn, start: float, end: float) -> list[str]:
    """Eval-side jobs running at any point of [start, end], as 'by#id'."""
    rows = conn.execute("SELECT id, requested_by FROM jobs WHERE started_at <= ? AND COALESCE(finished_at, ?) >= ? "
                        "AND (finished_at IS NOT NULL OR state = 'running') AND requested_by IN (%s)"
                        % ",".join("?" * len(EVAL_JOBS)), (end, end + 1, start, *EVAL_JOBS)).fetchall()
    return [f"{r['requested_by']}#{r['id']}" for r in rows]


def _evals_at(conn, at: float) -> list[str]:
    return _evals_during(conn, at, at)


def _clean(text: str, n: int = 80) -> str:
    """A job or deploy detail with paths dropped, so a printout carries no home directory."""
    return re.sub(r"/\S*", "<path>", text or "")[:n]


def _episodes(stamps: list[float]) -> list[tuple[float, float, int]]:
    out: list = []
    for t in sorted(stamps):
        if out and t - out[-1][1] <= GAP_S:
            out[-1] = (out[-1][0], t, out[-1][2] + 1)
        else:
            out.append((t, t, 1))
    return out


def incidents(conn, since: float, now: float, episodes=None) -> list[dict]:
    """Every time serving degraded in the window, with the eval jobs and eval requests that overlapped it."""
    out = []
    for e in pressure_episodes(since) if episodes is None else episodes:
        out.append({"at": e["start"], "what": "memory pressure above normal",
                    "detail": f"{((e['end'] or now) - e['start']) / 60:.0f} min",
                    "evals": _evals_during(conn, e["start"], e["end"] or now)})
    probes = defaultdict(list)
    for r in conn.execute("SELECT at, lane FROM lane_probes WHERE outcome = 'down' AND at >= ?", (since,)).fetchall():
        probes[r["lane"]].append(r["at"])
    for lane, stamps in probes.items():
        for a, b, n in _episodes(stamps):
            out.append({"at": a, "what": f"lane {lane} probe down", "detail": f"{n} probes over {(b - a) / 60:.0f} min",
                        "evals": _evals_during(conn, a, b)})
    for r in work_rows(conn, since):
        if r["error_class"]:
            near = conn.execute("SELECT COUNT(*) FROM gateway_requests WHERE purpose = ? AND at BETWEEN ? AND ?",
                                (purpose.EVAL, r["at"] - 60, r["at"] + 60)).fetchone()[0]
            out.append({"at": r["at"], "what": f"work request failed on {r['alias']}", "detail": r["error_class"],
                        "evals": _evals_at(conn, r["at"]), "eval_requests_60s": near})
    for r in conn.execute("SELECT at, outcome FROM watchdog_actions WHERE at >= ? AND dry_run = 0 "
                          "AND criterion = 'memory_warn' AND outcome LIKE 'unloaded%'", (since,)).fetchall():
        out.append({"at": r["at"], "what": "watchdog unloaded a model for memory", "detail": _clean(r["outcome"]),
                    "evals": _evals_at(conn, r["at"])})
    for r in conn.execute("SELECT started_at, outcome, detail FROM deploys WHERE started_at >= ? "
                          "AND outcome IN ('failed', 'rolled_back', 'interrupted')", (since,)).fetchall():
        out.append({"at": r["started_at"], "what": f"deploy {r['outcome']}", "detail": _clean(r["detail"]),
                    "evals": _evals_at(conn, r["started_at"])})
    return sorted(out, key=lambda i: i["at"])


def day_count(conn, day: str) -> dict:
    """work requests on one local day (YYYY-MM-DD), per lane and hour, with the first and last row id."""
    t0 = time.mktime(time.strptime(day, "%Y-%m-%d"))
    rows = work_rows(conn, t0, t0 + DAY)
    per = by_hour(rows)
    return {"day": day, "n": len(rows), "by_lane": {k: v["n"] for k, v in per["lanes"].items()},
            "by_hour": {h: v["n"] for h, v in per["hours"].items() if v["n"]},
            "first_id": min((r["id"] for r in rows), default=None), "last_id": max((r["id"] for r in rows), default=None)}


def report(conn, days: int = 30, now: float | None = None, plan: dict | None = None, day: str = "") -> dict:
    now = time.time() if now is None else now
    since = now - days * DAY
    rows = work_rows(conn, since)
    per = by_hour(rows)
    eval_n = conn.execute("SELECT COUNT(*) FROM gateway_requests WHERE at >= ? AND purpose = ?",
                          (since, purpose.EVAL)).fetchone()[0]
    deleg = conn.execute("SELECT lane, COUNT(*) FROM delegations WHERE at >= ? GROUP BY lane", (since,)).fetchall()
    return {"days": days, "since": since, "work": len(rows), "eval": eval_n, "per": per,
            "delegations": {r[0]: r[1] for r in deleg},
            "held": held(plan, per["lanes"], days * 24.0), "cost": eval_cost(conn, since, now),
            "incidents": incidents(conn, since, now), "day": day_count(conn, day) if day else None,
            "plan": {"bytes": (plan or {}).get("bytes"), "budget": (plan or {}).get("budget_bytes")}}
