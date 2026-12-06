"""When real service requests arrive, what the serving reserve holds, and what it costs evals (#2321)."""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict

from harness import cuts
from harness import job_state as js
from harness import machine_scope, node_state, paths, purpose, usage

DAY = 86400.0
#: Jobs that run evals, discovery or measurements: what can contend with serving.
EVAL_JOBS = ("discover", "adopt", "reverify", "incumbent-fill")
#: Probe or error rows closer than this are one incident.
GAP_S = 3600.0
GIB = 1024 ** 3
#: Days of purpose=work requests that decide which hours of the day a pinned lane is held in. #2322.
HOLD_DAYS = 30
#: Work requests a lane needs in an hour of the day over HOLD_DAYS to be held through it. #2322.
HOLD_MIN_REQUESTS = 1
#: A lane with a work request this recently is held whatever its history says: the on-demand reload. #2322.
LIVE_S = 1800.0
_MONIT = re.compile(r"^\[(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)([+-]\d{4})\] \w+\s*: '?memory_pressure'? status (failed|succeeded)")


def _here(conn, rule: str) -> tuple[str, tuple]:
    return machine_scope.here(conn, rule)


def _evals() -> tuple[str, tuple]:
    return ",".join("?" * len(EVAL_JOBS)), EVAL_JOBS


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
    waits, wa = _here(conn, "jobs.claimable")
    q = ("SELECT id, requested_by, note, reason, created_at, started_at, finished_at, state FROM jobs "
         f"WHERE {waits} AND created_at >= ? AND (note LIKE ? OR note LIKE ? OR reason = ?)")
    got = []
    for r in conn.execute(q, (*wa, since, f"{js.WAITS_NODE}%", f"{js.WAITS_MEMORY}%", js.NEVER_FITS)).fetchall():
        end = r["started_at"] or r["finished_at"] or now
        kind = ("refused: never fits" if r["reason"] == js.NEVER_FITS else
                "waits for memory" if r["note"].startswith(js.WAITS_MEMORY) else
                "waits: memory pressure" if node_state.PRESSURE in r["note"] else "waits: node busy")
        got.append({"id": r["id"], "by": r["requested_by"], "kind": kind, "wait_h": max(end - r["created_at"], 0) / 3600})
    kinds: dict = {}
    for g in got:
        k = kinds.setdefault(g["kind"], {"jobs": 0, "wait_h": 0.0})
        k["jobs"] += 1
        k["wait_h"] += g["wait_h"]
    mine, ma = _here(conn, "holds.mine")
    holds = [{"kind": h["kind"], "said": h["said"], "hours": (min(h["released_at"] or now, now) - max(h["held_at"], since)) / 3600}
             for h in conn.execute(f"SELECT kind, said, held_at, released_at FROM holds WHERE {mine} AND held_at < ? "
                                   "AND COALESCE(released_at, ?) > ?", (*ma, now, now + 1, since)).fetchall()]
    ran_here, ra = _here(conn, "jobs.claimed")
    marks, names = _evals()
    ran = conn.execute("SELECT COUNT(*), COALESCE(SUM(COALESCE(finished_at, ?) - started_at), 0) / 3600.0 FROM jobs "
                       f"WHERE {ran_here} AND started_at >= ? AND (finished_at IS NOT NULL OR state = 'running') "
                       f"AND requested_by IN ({marks})", (now, *ra, since, *names)).fetchone()
    return {"kinds": kinds, "holds": holds, "eval_jobs": ran[0], "eval_job_hours": ran[1],
            "eval_busy_share": _busy_share(conn, since, now)}


def _busy_share(conn, since: float, now: float) -> float:
    """The share of the window with at least one eval-side job running."""
    here, ha = _here(conn, "jobs.claimed")
    marks, names = _evals()
    spans = sorted((max(r["started_at"], since), min(r["finished_at"] or now, now)) for r in conn.execute(
        f"SELECT started_at, finished_at FROM jobs WHERE {here} AND started_at IS NOT NULL AND started_at < ? "
        f"AND (finished_at IS NOT NULL OR state = 'running') AND COALESCE(finished_at, ?) > ? AND requested_by IN ({marks})",
        (*ha, now, now + 1, since, *names)).fetchall())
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
    here, ha = _here(conn, "jobs.claimed")
    marks, names = _evals()
    rows = conn.execute(f"SELECT id, requested_by FROM jobs WHERE {here} AND started_at <= ? AND COALESCE(finished_at, ?) >= ? "
                        f"AND (finished_at IS NOT NULL OR state = 'running') AND requested_by IN ({marks})",
                        (*ha, end, end + 1, start, *names)).fetchall()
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
    probed, pa = _here(conn, "lane_probes.mine")
    for r in conn.execute(f"SELECT at, lane FROM lane_probes WHERE {probed} AND outcome = 'down' AND at >= ?", (*pa, since)).fetchall():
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
    from harness import watchdog as wd
    dogs, da = _here(conn, "watchdog_actions.mine")
    for r in conn.execute(f"SELECT at, outcome FROM watchdog_actions WHERE {dogs} AND at >= ? AND dry_run = 0 "
                          "AND criterion = 'memory_warn' AND action = ? AND result = ?", (*da, since, wd.UNLOAD, wd.ACTED)).fetchall():
        out.append({"at": r["at"], "what": "watchdog unloaded a model for memory", "detail": _clean(r["outcome"]),
                    "evals": _evals_at(conn, r["at"])})
    deployed, dpa = _here(conn, "deploys.mine")
    for r in conn.execute(f"SELECT started_at, outcome, detail FROM deploys WHERE {deployed} AND started_at >= ? "
                          "AND outcome IN ('failed', 'rolled_back', 'interrupted')", (*dpa, since)).fetchall():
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
    from harness import serving_hold
    deleg = conn.execute("SELECT lane, COUNT(*) FROM delegations WHERE at >= ? GROUP BY lane", (since,)).fetchall()
    return {"days": days, "since": since, "work": len(rows), "eval": eval_n, "per": per,
            "delegations": {r[0]: r[1] for r in deleg}, "reloads": serving_hold.reloads(since),
            "held": held(plan, per["lanes"], days * 24.0), "cost": eval_cost(conn, since, now),
            "incidents": incidents(conn, since, now), "day": day_count(conn, day) if day else None,
            "plan": {"bytes": (plan or {}).get("bytes"), "budget": (plan or {}).get("budget_bytes")}}


def asked_since(conn, plan: dict | None, since: float) -> list[tuple[str, float]]:
    """(pinned stem, start) of each purpose=work request since `since` on a lane pinned in `plan`, oldest first; eval, probe and watchdog rows are not work. #2322."""
    stems = {lane: e["stem"] for lane, e in ((plan or {}).get("lanes") or {}).items() if e.get("stem")}
    return [(stems[_lane(r)], r["at"]) for r in work_rows(conn, since) if _lane(r) in stems]


def hold_split(conn, plan: dict | None, now: float | None = None) -> dict | None:
    """The pinned stems held and released in the local hour of `now`: held when a lane on one had HOLD_MIN_REQUESTS work requests in this hour of the day over HOLD_DAYS or any in the last LIVE_S; None when the history cannot be read. Eval, probe and watchdog rows are not purpose work. #2322."""
    now = time.time() if now is None else now
    lanes = (plan or {}).get("lanes") or {}
    try:
        got = conn.execute(f"SELECT lane, alias, at, {usage.ENDED_SQL} AS ended FROM gateway_requests WHERE at >= ? AND at <= ? AND purpose = ?",
                           (now - HOLD_DAYS * DAY, now, purpose.WORK)).fetchall()
    except Exception:  # noqa: BLE001 - history that cannot be read holds nothing back
        return None
    hour = _local(now).tm_hour
    seen, live = Counter(), set()
    for r in got:
        lane = _lane(r)
        if _local(r["at"]).tm_hour == hour:
            seen[lane] += 1
        if r["ended"] >= now - LIVE_S:
            live.add(lane)
    busy = {lane for lane in lanes if seen[lane] >= HOLD_MIN_REQUESTS or lane in live}
    if thin := [lane for lane in lanes if 0 < seen[lane] < HOLD_MIN_REQUESTS and lane not in live]:
        cuts.cut("demand_hold_min_requests", f"pinned lane(s) {', '.join(thin)} had work this hour of the day, too few to hold",
                 kept=0, dropped=len(thin), conn=conn)
    if soon := [lane for lane in lanes if seen[lane] < HOLD_MIN_REQUESTS and lane in live]:
        cuts.cut("demand_live", f"pinned lane(s) {', '.join(soon)} held by a work request just now in a released hour",
                 kept=len(soon), dropped=0, conn=conn)
    stems = {lane: e["stem"] for lane, e in lanes.items() if e.get("stem")}
    held = {stems[lane] for lane in busy if lane in stems}
    return {"held": sorted(held), "released": sorted(set(stems.values()) - held), "hour": hour}
