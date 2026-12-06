"""`soh demand`: When real service requests arrive, what the serving reserve holds, and what it costs evals (#2321)."""
from __future__ import annotations

import time

from harness.commands.common import emit, note

WDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def add_parser(sub) -> None:
    p = sub.add_parser("demand", help="when real service requests arrive by hour and lane, what the serving "
                       "reserve holds against the hours it was called, what it cost evals, and every serving incident")
    p.add_argument("--days", type=int, default=30, help="window in days (default 30)")
    p.add_argument("--day", default="", metavar="YYYY-MM-DD", help="also count one local day, to reconcile by hand")
    p.set_defaults(func=cmd_demand)


def _stamp(at: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(at))


def cmd_demand(a) -> int:
    from harness import demand, interactive
    from harness import memory_store as ms

    conn = ms.connect()
    try:
        rep = demand.report(conn, days=a.days, plan=interactive.read(), day=a.day)
    finally:
        conn.close()
    per, days = rep["per"], rep["days"]
    note(f"last {days} days: {rep['work']} work requests, {rep['eval']} eval requests "
         f"(work is {rep['work'] / max(rep['work'] + rep['eval'], 1):.1%} of the two)")
    note("\n1. work requests by local hour (days = distinct dates with one)")
    note(f"{'hour':<5} {'reqs':>6} {'days':>5}")
    for h, v in per["hours"].items():
        note(f"{h:02d}:00 {v['n']:>6} {v['days']:>5}")
    idle = [f"{h:02d}" for h, v in per["hours"].items() if v["days"] <= max(days // 10, 1)]
    note(f"hours with work on {max(days // 10, 1)} date(s) or fewer of {days}: {' '.join(idle) or 'none'}")
    note("by weekday: " + "  ".join(f"{WDAYS[d]} {n}" for d, n in per["wdays"].items()))
    note(f"\n{'lane':<10} {'reqs':>6} {'hours used':>11} {'of':>5} {'peak hour':>10} {'peak day':>9}")
    for lane, v in sorted(per["lanes"].items(), key=lambda kv: -kv[1]["n"]):
        note(f"{lane:<10} {v['n']:>6} {v['hours_used']:>11} {days * 24:>5} {v['top_hour']:>7}:00 {WDAYS[v['top_wday']]:>9}")
    note("MCP delegations (local_decide, local_complete, ask): " +
         (", ".join(f"{k} {v}" for k, v in sorted(rep["delegations"].items())) or "none"))
    note("\n2. memory held by the interactive server against hours called")
    if not rep["held"]:
        note("no interactive plan on this machine")
    else:
        note(f"{'lane':<9} {'model':<30} {'GiB':>6} {'hours used':>11} {'idle':>6} {'GiB-h idle':>11}")
        for h in rep["held"]:
            note(f"{h['lane']:<9} {h['model'][:30]:<30} {h['gib']:>6.1f} {h['hours_used']:>11} "
                 f"{h['idle_share']:>6.1%} {h['gib_hours_idle']:>11.0f}")
        pl = rep["plan"]
        note(f"pinned {(pl['bytes'] or 0) / 1024 ** 3:.1f} GiB of a {(pl['budget'] or 0) / 1024 ** 3:.1f} GiB budget")
    from harness import serving_hold
    note("\nreloads of a released lane for a work request (seconds from the request to the lane loaded)")
    for ln in serving_hold.lines(rep["reloads"]):
        note(ln)
    cost = rep["cost"]
    note(f"\n3. what the reserve cost evals: {cost['eval_jobs']} eval-side jobs ran {cost['eval_job_hours']:.0f} h")
    for k, v in sorted(cost["kinds"].items()):
        note(f"  {k}: {v['jobs']} jobs, {v['wait_h']:.1f} h from queued to start")
    for h in cost["holds"]:
        note(f"  owner hold {h['kind']}: {h['hours']:.1f} h ({h['said'][:50]})")
    inc = rep["incidents"]
    over = sum(1 for i in inc if i["evals"])
    note(f"\n4. serving incidents: {len(inc)}, {over} with an eval-side job running at the time "
         f"(an eval-side job ran during {cost['eval_busy_share']:.0%} of the window, so overlap alone is not cause)")
    for i in inc:
        extra = f" eval requests within 60s: {i['eval_requests_60s']}" if "eval_requests_60s" in i else ""
        ev = i["evals"]
        names = ", ".join(ev[:3]) + (f" +{len(ev) - 3}" if len(ev) > 3 else "")
        note(f"  {_stamp(i['at'])} {i['what']} ({i['detail']}) evals: {names or '-'}{extra}")
    if rep["day"]:
        d = rep["day"]
        note(f"\nday {d['day']}: {d['n']} work requests, ids {d['first_id']}..{d['last_id']}, by lane {d['by_lane']}")
        note(f"  by hour {d['by_hour']}")
    emit(**{k: v for k, v in rep.items() if k != "since"})
    return 0
