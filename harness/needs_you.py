"""The status page's Needs-you band: every condition that stops work, and the alert when one starts or clears (#2134)."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from harness import alert_policy, atomic_file, cuts, monitor

#: Seconds a failed job stays in the band, unless a later job of its title has run since.
FAILED_WINDOW_S = 86400.0
#: Seconds a paused job may sit before the band names it; the queue puts the rest back itself.
PAUSED_GRACE_S = 3600.0
#: Passes in a row a condition must be gone before its clearing is alerted.
CLEAR_PASSES = 2
#: Monit alert kinds that name a stop of their own: the others have their section (store, deploy) or are not stops.
MONIT_KINDS = ("memory", "disk", "disk-pause", "volume", "volume-low")
#: Seconds after a deploy ends that its own transients may still show: one monit cycle to lift the pause or re-run a check, one for the pass that reads it. #2153.
SETTLE_S = 2 * monitor.CYCLE_S
#: Monit checks of the units a deploy's reinstall restarts.
SERVICE_PREFIX = "service_"
KIND = "needs-you"
SERVICE = "needs-you/"
STATE = "needs-you.json"


def cond(key: str, title: str, why: str, *, since=None, fix=(), none: str = "", source: str = "", alert: bool = True,
         line: str = "", pairs=None, facts=None) -> dict:
    """One thing that stops work: `fix` is the (action, arg) buttons that clear it, `none` says why there is no button."""
    got = {"key": key, "title": title, "why": why, "since": since, "fix": [{"action": a, "arg": g} for a, g in fix],
           "none": none, "source": source, "alert": alert, "line": line or (f"{title}: {why}" if why else title)}
    got = {**got, "facts": facts} if facts else got
    return {**got, "pairs": pairs} if pairs is not None else got


def read_picks(conn, now: float) -> dict:
    """The blind A/B items a perceptual lane's holdout win waits on. #2183."""
    from harness import owner_picks
    return owner_picks.read(conn, now)


def _picks(r: dict) -> list[dict]:
    """One condition per waiting item; its pairs carry the blind media and the pick buttons, no model name."""
    out = []
    for i in ((r.get("stops") or {}).get("picks") or {}).get("items") or []:
        out.append(cond(f"picks-{i['id']}", f"Pick the better {i['lane']} output",
                        f"{i['open']} of {len(i['pairs'])} blind pairs wait for you; the models stay hidden until every pair is picked",
                        since=i.get("since"), source="picks", pairs=i["pairs"],
                        line=f"{i['lane']}: {i['open']} blind pair(s) wait for your picks"))
    return out


def owner_items(conds: list[dict]) -> list[dict]:
    """The conditions the owner can act on: a button that fixes it, or the blind pairs to pick. The rest are stops with nothing to press. #2188."""
    return [c for c in conds if c.get("fix") or c.get("pairs") is not None]


def read_runtimes(conn) -> dict:
    """Runtime releases the trial held (every incumbent held) whose pin in the repo has not moved. #2295."""
    from harness import runtime_trials
    if conn is None:
        return {"rows": [], "why": "store down: runtime trials not read"}
    return {"rows": runtime_trials.held_for_move(conn)}


def read_serving(now: float) -> dict:
    """Lanes the probe has seen fail for over an hour, from the rows it shipped here. #2320."""
    from harness import serving_probe
    rep = serving_probe.report(serving_probe.load(serving_probe.shipped_path()), now)
    return {"rows": [{"lane": k, "since": v["failing_since"], "why": (v["last_failure"] or {}).get("reason", "")}
                     for k, v in rep.items() if v["outage"]]}


def read_capacity(now: float) -> dict:
    """Whether evals have had no leftover from serving's capacity.json for STARVE_ALERT_S; only with capacity_source file. #2415."""
    from harness import capacity
    since = capacity.starved_since() if capacity.from_file() else None
    if since is None or now - since < capacity.STARVE_ALERT_S:
        return {"rows": []}
    return {"rows": [{"since": since, "why": capacity.gate(now) or "no leftover"}]}


def read_fseventsd(now: float) -> dict:
    """The newest fseventsd reading as a line, and a row when it is RUNAWAY and fresh with when the run began and its growth. #2477."""
    from harness import fseventsd
    rows = fseventsd.readings(now - fseventsd.HISTORY_S)
    since, line = fseventsd.runaway_since(rows), fseventsd.line(rows, now)
    got = {"rows": [], "line": line, "restart_line": "", "failed": None}
    try:
        acts = fseventsd.restarts(now - fseventsd.HISTORY_S)
        got.update(restart_line=fseventsd.restart_line(acts, now), failed=fseventsd.restart_failure(acts, rows))
    except ValueError as exc:
        got["restart_line"] = f"fseventsd: the restart log cannot be read: {exc}"
    if since is None or now - rows[-1]["at"] > fseventsd.FRESH_S:
        return got
    last = rows[-1]
    return {**got, "rows": [{"since": since, "pid": last["pid"], "rss_bytes": last["rss_bytes"], "rate": fseventsd.rate_per_hour(rows)}]}


def read_watchdog(now: float) -> dict:
    """The watchdog's beat as a line, and a row once its last completed run is STALE_S old: raised from here because the watchdog cannot raise its own hang. #2487."""
    from harness import watchdog_beat
    got = watchdog_beat.last()
    since = watchdog_beat.stale_since(now, got)
    rows = [] if since is None else [{"since": since, "age_s": now - since, "started": (got or {}).get("started"), "pid": (got or {}).get("pid")}]
    return {"rows": rows, "line": watchdog_beat.line(now, got)}


def _watchdog(r: dict) -> list[dict]:
    rows = ((r.get("stops") or {}).get("watchdog") or {}).get("rows") or []
    return [cond("watchdog-stale", "The watchdog has not completed a run", f"the last one finished {x['age_s'] / 60:.0f} min ago",
                 since=x["since"], source="watchdog", facts={"pid": x.get("pid"), "started": x.get("started")},
                 none="its log shows where a run stopped; a run past its deadline dumps every thread's stack there")
            for x in rows]


def _fseventsd(r: dict) -> list[dict]:
    rows = ((r.get("stops") or {}).get("fseventsd") or {}).get("rows") or []
    out = []
    for x in rows:
        gib = x["rss_bytes"] / 1024 ** 3
        grew = "" if x.get("rate") is None else f", {x['rate'] / 1024 ** 3:+.2f} GiB per hour"
        out.append(cond("fseventsd-runaway", f"fseventsd is holding {gib:.1f} GiB", f"pid {x['pid']}{grew}", since=x["since"],
                        source="fseventsd", facts={"pid": x["pid"], "gib": round(gib, 1)},
                        none="save evidence first, then sudo kill -TERM the pid; launchctl kickstart -k is refused by SIP"))
    f = ((r.get("stops") or {}).get("fseventsd") or {}).get("failed")
    if f:
        gib = f["old_bytes"] / 1024 ** 3
        out.append(cond("fseventsd-restart-failed", "The automatic fseventsd restart did not complete", f"pid {f['old_pid']} at {gib:.1f} GiB: {f.get('reason') or f['outcome']}",
                        since=f["at"], source="fseventsd", facts={"pid": f["old_pid"], "gib": round(gib, 1), "evidence": f.get("evidence_dir") or ""},
                        none="the daemon's log line says why; clear it by hand with sudo kill -TERM the pid"))
    return out


def _capacity(r: dict) -> list[dict]:
    rows = ((r.get("stops") or {}).get("capacity") or {}).get("rows") or []
    return [cond("capacity-starved", "Evals have no memory left over by serving", x["why"], since=x["since"], source="capacity",
                 none="evals read capacity.json from serving; it clears when serving writes it again with leftover")
            for x in rows]


def _serving(r: dict) -> list[dict]:
    rows = ((r.get("stops") or {}).get("serving") or {}).get("rows") or []
    if not rows:
        return []
    why = "; ".join(f"{x['lane']}: {x['why']}" for x in rows)
    return [cond("serving-failing", "Lanes the serving probe cannot use: " + ", ".join(x["lane"] for x in rows), why,
                 since=min(x["since"] for x in rows), source="serving", facts={"lanes": [x["lane"] for x in rows]},
                 none="the probe calls each lane through MCP; it clears when a call passes")]


def _runtimes(r: dict) -> list[dict]:
    out = []
    for x in ((r.get("stops") or {}).get("runtimes") or {}).get("rows") or []:
        out.append(cond(f"runtime-pin-{x['runtime']}", f"Move the {x['runtime']} pin to {x['version']}", x["detail"],
                        since=x.get("at"), source="runtimes",
                        facts={k: x[k] for k in ("runtime", "version", "pin", "file", "name")},
                        none=f"set {x['name']} in {x['file']} (now {x['pin']}) and regenerate its model-type snapshot; the stop clears once the repo pins {x['version']}",
                        line=f"{x['runtime']} {x['pin']} -> {x['version']} held: the pin can move"))
    return out


def read_holds(conn, now: float) -> dict:
    from harness import hold
    if conn is None:
        return {"rows": [], "why": "store down: holds not read"}
    return {"rows": [{k: h.get(k) for k in ("kind", "said", "held_at", "until")} for h in hold.actives(conn, now)]}


def read_jobs(conn, now: float) -> dict:
    """Failed jobs not run again since, running jobs past every watchdog limit, and paused jobs, as the jobs table says."""
    from harness import deploy, watchdog
    from harness import workqueue as wq
    if conn is None:
        return {"rows": [], "why": "store down: jobs not read"}
    here, args = wq._claimed(conn)
    live = (wq.PENDING, wq.RUNNING, wq.DONE)
    rows = conn.execute(
        "SELECT id, title, kind, state, note, reason, rc, started_at, finished_at FROM jobs "
        f"WHERE {here} AND ((state = ? AND finished_at >= ? AND kind != ? AND NOT EXISTS "
        "(SELECT 1 FROM jobs n WHERE n.title = jobs.title AND n.id > jobs.id AND n.state IN (?, ?, ?))) "
        "OR state IN (?, ?)) ORDER BY id",
        (*args, wq.FAILED, now - FAILED_WINDOW_S, deploy.KIND, *live, wq.RUNNING, wq.PAUSED)).fetchall()
    limit = max(watchdog.long_run_limits().values())
    out = []
    for r in rows:
        began = r["started_at"] or r["finished_at"]
        if r["state"] == wq.RUNNING and (not began or now - float(began) <= limit):
            continue
        if r["state"] == wq.PAUSED and (not began or now - float(began) <= PAUSED_GRACE_S):
            continue
        out.append({"id": wq.label(r["id"]), "title": r["title"], "kind": r["kind"], "state": r["state"],
                    "why": r["note"] or r["reason"] or (f"exited {r['rc']}" if r["rc"] is not None else ""),
                    "at": r["finished_at"] if r["state"] == wq.FAILED else began, "limit_s": limit})
    return {"rows": out}


def read_incumbent() -> dict:
    from harness import incumbent_down
    return {"rows": [{"lane": lane, **v} for lane, v in sorted(incumbent_down.read().items())]}


def read_gateway() -> dict:
    from harness import gateway_degraded
    return {"mark": gateway_degraded.read()}


def read_tip() -> dict:
    """The mark deploy.poll leaves while main's newest commit has no passing local-gate or CI result. #2310."""
    from harness import deploy
    return {"mark": deploy.tip_mark()}


def read_unserved(conn) -> dict:
    """Main's tip when it has passed the gate and no release serves it, from when main moved. #2313."""
    from harness import deploy
    if conn is None:
        return {"mark": None, "why": "store down: deploys not read"}
    return {"mark": deploy.unserved_mark(conn)}


def read_deploying(now: float, queue: dict | None = None) -> dict:
    """The newest deploy's record, and the record of the deploy holding the queue pause: each running or when it ended."""
    from harness import deploy
    held = ((queue or {}).get("deploy_hold") or {}).get("id")
    return {"newest": deploy.activity(now), "held": deploy.activity(now, held) if held is not None else None}


def _settling(act: dict | None, now: float) -> bool:
    """Whether a deploy is at work, or ended less than SETTLE_S ago: what it restarts may be down, a pause of its may await its lift."""
    if not act:
        return False
    if act.get("running"):
        return True
    if act.get("finished_at") is None or not 0 <= now - act["finished_at"] < SETTLE_S:
        return False
    cuts.cut("harness/needs_you.py:SETTLE_S", f"deploy {act.get('id')} ended {now - act['finished_at']:.0f} s ago: its transients stay out of the band")
    return True


def _deploying(r: dict) -> bool:
    return _settling(((r.get("stops") or {}).get("deploying") or {}).get("newest"), r["generated"])


def read_router() -> dict:
    from harness import gguf
    return {"pending": gguf.pending()}


def read_confirms(conn, now: float) -> dict:
    """Held holdout wins with more than one paused confirm job: the pile `soh adopt --confirm-cleanup` clears. #2201."""
    from harness import workqueue as wq
    if conn is None:
        return {"rows": [], "why": "store down: confirm jobs not read"}
    return {"rows": [{"verdict": v, "paused": n} for v, n in sorted(wq.confirm_counts(conn, (wq.PAUSED,)).items()) if n > 1]}


def read_reverify(conn) -> dict:
    """Served lanes whose cases gap the last few re-runs did not close: reverify stops queueing them. #2242."""
    from harness import reverify
    if conn is None:
        return {"rows": [], "why": "store down: reverify not read"}
    return {"rows": reverify.stalled(conn)}


def read_egress(conn, now: float) -> dict:
    """Used and cap of the 24 h download window, and the day's stop. #2245."""
    from harness import egress
    if conn is None:
        return {"windows": [], "stopped": "", "why": "store down: downloads not read"}
    return egress.status(conn, now)


def read_canary() -> dict:
    """What the weekly canary's newest receipt says is wrong, "" when nothing is or it has never run. #2317."""
    from harness import canary
    return {"line": canary.morning_line() if canary.latest() is not None else ""}


def read_proposals() -> dict:
    """Holdout case sources the night's screens proposed: each is an owner decision with its evidence. #2257."""
    from harness import holdout_sample
    return {"rows": [{"source": r["source"], "lane": r["lane"], "line": r["draft"]["line"]} for r in holdout_sample.proposals()
                     if r.get("draft")]}


def read_gate() -> dict:
    from harness import merge_gate
    return {"rows": [{"head": h, "text": v["text"], "tries": v["tries"]} for h, v in merge_gate.stranded().items()]}


#: Monit states that mean the service passes now; "not monitored" and "initializing" say nothing either way.
_MONIT_PASSING = re.compile(r"^(ok|running|accessible|online.*|status ok)$", re.I)


def _passing(live: dict | None) -> dict[str, bool]:
    live = live or {}
    return {c["check"]: bool(_MONIT_PASSING.match(c["state"])) for c in live.get("checks") or [] if live.get("running")}


def reconcile_monit(live: dict | None, home: Path | None = None) -> list[dict]:
    """Write the 'recovered' line a monit restart dropped, for each open alert whose check monit reports passing. #2150."""
    from harness import monitor
    return monitor.reconcile({k for k, ok in _passing(live).items() if ok}, home)


#: How each alert kind stops being open; closed() applies the rule, a kind with none fails a test. #2274.
RECOVERED_BY, DEPLOYED_BY, WINDOW_BY, SUPERSEDED_BY, SYNCED_BY = "recovered", "deployed", "window", "superseded", "synced"
CLOSE = {"disk": RECOVERED_BY, "disk-pause": RECOVERED_BY, "disk-held": RECOVERED_BY, "volume": RECOVERED_BY,
         "volume-low": RECOVERED_BY, "memory": RECOVERED_BY, "service": RECOVERED_BY, "store": RECOVERED_BY,
         "store-backup": RECOVERED_BY, "queue-stale": RECOVERED_BY, "gateway-degraded": RECOVERED_BY,
         "deploy": DEPLOYED_BY, "gpu-refused": WINDOW_BY, "readings-disagree": WINDOW_BY, "needs-you": SYNCED_BY, "recovered": RECOVERED_BY}
#: The services a `service` alert names that no monit check watches; each says what closes its alert.
SERVICE_CLOSE = {"queue": WINDOW_BY, "interactive": WINDOW_BY, "screen": RECOVERED_BY, "gateway-switch": RECOVERED_BY}
#: needs-you keys whose alert a newer alert for the same resource replaces.
SUPERSEDED_PREFIXES = ("monit-", "check-")
STOP_WINDOW_S = FAILED_WINDOW_S
_JOB_LINE = re.compile(r"^job (\d+) .*refused, never started")


def _job_failed(conn, job_id: int) -> bool | None:
    from harness import job_state as js
    row = conn.execute("SELECT state FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return None if row is None else row[0] == js.FAILED


_SHA = re.compile(r"\b[0-9a-f]{12,40}\b")


def closed(a: dict, found: list[dict], now: float, deployed_at: float | None = None, conn=None, serves=None) -> str:
    """Why the open alert `a` no longer holds, '' while it does: its kind's close condition, read from the log and the store. #2274."""
    kind, svc, at = a.get("kind"), str(a.get("service")), float(a.get("at") or 0)
    if kind == "deploy":
        if deployed_at is not None and deployed_at > at:
            return "a later deploy succeeded"
        named = _SHA.findall(str(a.get("description") or ""))
        return "the commit it names is serving" if serves and any(serves(s) for s in named) else ""
    if kind == "needs-you" and svc.removeprefix(SERVICE).startswith(SUPERSEDED_PREFIXES):
        target = svc.removeprefix(SERVICE).split("-", 1)[1]
        if any(b.get("service") == target and float(b.get("at") or 0) > at for b in found):
            return f"a newer {target} alert replaces it"
        return ""
    window = kind in ("gpu-refused", "readings-disagree") or (kind == "service" and SERVICE_CLOSE.get(svc) == WINDOW_BY)
    if not window:
        return ""
    if now - at > STOP_WINDOW_S:
        return f"older than {STOP_WINDOW_S / 3600:g} h"
    refused = _JOB_LINE.match(str(a.get("description") or ""))
    if kind == "service" and svc == "queue" and refused and conn is not None:
        if _job_failed(conn, int(refused.group(1))) is False:
            return f"job {refused.group(1)} is no longer refused"
    return ""


def read_monit(now: float, home: Path | None = None, live: dict | None = None, conn=None) -> dict:
    """The monit alerts still open in the log whose service monit does not now report passing and whose own close condition has not been met. #2143, #2274."""
    from harness import deploy, monitor
    state = _passing(live)
    found = [a for a in monitor.still_open(monitor.alerts(0, home)) if not state.get(a.get("service"), False)]
    try:
        at = deploy.deployed_at(conn) if conn is not None else None
    except Exception:  # noqa: BLE001 - an unreadable deploy history closes nothing
        at = None
    def serves(sha: str) -> bool:
        try:
            return deploy.serves(conn, sha)
        except Exception:  # noqa: BLE001 - an unreadable deploy state closes nothing
            return False
    return {"open": [{k: a.get(k) for k in ("at", "kind", "service", "description")}
                     for a in found if not closed(a, found, now, at, conn, serves if conn is not None else None)]}


def _age(t, now: float) -> str:
    return "" if not t else f"{max(0.0, now - float(t)) / 3600:.1f} h"


def unit_names(r: dict) -> list[str]:
    """The units the page may restart: each one features says is broken, the gateway while marked degraded, a monit service that is down."""
    names = [x["name"] for x in (r.get("features") or {}).get("rows") or [] if x["kind"] == "unit" and x["state"] == "broken"]
    if ((r.get("stops") or {}).get("gateway") or {}).get("mark") is not None:
        names.append("gateway")
    names += [a["service"].removeprefix("service_") for a in ((r.get("stops") or {}).get("monit") or {}).get("open") or []
              if a["kind"] == "service" and str(a["service"]).startswith("service_")]
    return list(dict.fromkeys(names))


def _release(scope: str) -> str:
    return "benchmarks_release" if scope == "benchmarks" else "gate_release"


def _holds(r: dict) -> list[dict]:
    from harness import hold
    out = []
    for h in (r.get("stops") or {}).get("holds", {}).get("rows") or []:
        what = ("Benchmarks held: no sweep, reverify or measurement job starts" if h["kind"] == hold.BENCHMARKS
                else "The GPU gate is held: no batch GPU job or deploy starts")
        until = f", until {hold._at(h['until'])}" if h.get("until") else ""
        out.append(cond(f"hold-{h['kind']}", what, f"{h['said']}{until}", since=h["held_at"], source="holds",
                        fix=[(_release(h["kind"]), "")]))
    return out


def _queue(r: dict) -> list[dict]:
    q = r["queue"]
    if q.get("error") or not q.get("paused"):
        return []
    who = f" ({q['who']})" if q.get("who") else ""
    held = q.get("deploy_hold")
    if held and held["live"]:
        return []
    if held and _settling(((r.get("stops") or {}).get("deploying") or {}).get("held"), r["generated"]):
        return []
    since = q.get("paused_since")
    title = "The queue is paused: no job starts"
    if held:
        title = "A deploy's queue pause is stuck: its process is gone"
    return [cond("queue-paused", title, f"{q.get('reason')}{who}",
                 since=since, source="queue", fix=[("queue_resume", "")],
                 line=f"queue paused {_age(since, r['generated'])}: {q.get('reason')}")]


def _discovery(r: dict, held: bool) -> list[dict]:
    from harness import status_page as sp
    d, now = r["discovery"], r["generated"]
    if d.get("error"):
        return []
    on = [("discovery_on", "")]
    queued = bool(((d.get("queued") or {}).get("jobs")))
    out = []
    if d.get("status") == "stalled":
        since = now - float(d["age_s"]) if d.get("age_s") is not None else d.get("started")
        wait = ", ".join(f"job {j['id']}" for j in (d.get("queued") or {}).get("jobs") or [])
        out.append(cond("discovery-stalled", "The discovery loop has stalled", d.get("line") or "", since=since,
                        source="discovery", fix=[] if queued else on, line=f"discovery stalled: {d.get('line')}",
                        none=f"a restart is queued ({wait}); it starts when the queue reaches it" if queued else ""))
    elif sp.discovery_failed(d) and not held and not queued:
        why = d.get("failure") or f"rc {d.get('rc')}"
        out.append(cond("discovery-failed", "The discovery loop failed", why, since=d.get("finished"),
                        source="discovery", fix=on, line=f"discovery failed: {why}"))
    if d.get("overdue") and d.get("status") != "stalled" and not held and not queued:
        out.append(cond("discovery-off", "Discovery is not running on its schedule", d["overdue"], since=d.get("started"),
                        source="discovery", fix=on, line=f"discovery overdue: {d['overdue']}"))
    sp_ = d.get("spend") or {}
    if sp.spend_stalled(sp_, now) and not held:
        out.append(cond("discovery-screens-nothing", "Discovery screens nothing",
                        f"no screen or measure since {sp._t(sp_.get('last_run_at'))} while {sp_['waiting']} candidate(s) wait",
                        since=sp_.get("last_run_at"), source="discovery", fix=on,
                        line=f"discovery screens nothing: no screen or measure since {sp._t(sp_.get('last_run_at'))} "
                             f"while {sp_['waiting']} candidate(s) wait"))
    if (d.get("feeds") or {}).get("reddit_missing"):
        why = d["feeds"]["reddit_missing"]
        out.append(cond("reddit-credentials", "Reddit sources are off", why, source="discovery", alert=False,
                        none="a one-time owner step; the sources switch themselves on once the credentials work",
                        line=f"reddit sources are off: {why}"))
    if sp.decision_stalled(sp_) and not held:
        last = sp_.get("last_decision_at")
        why = (f"{sp_['cycles_since']} discovery cycle(s) finished since the last verdict that was not queued (last "
               f"{sp._t(last)})")
        out.append(cond("discovery-no-decision", "Discovery decides nothing", why, since=last, source="discovery",
                        none="the lane gate, runner gaps or memory hold every candidate: soh lane-gate status, soh funnel",
                        line=f"discovery decides nothing: {why}"))
    for f in (d.get("feeds") or {}).get("dead") or []:
        why = f"{f['failures']} reads in a row failed: {f['last_error']}"[:300]
        out.append(cond(f"feed-dead-{f['name']}", f"Discovery source {f['name']} is dead", why,
                        since=f.get("last_fetched"), source="discovery",
                        none="fix its URL in harness/feeds.py or retire it there with the reason",
                        line=f"discovery source {f['name']} failed {f['failures']} reads in a row: {f['last_error']}"[:300]))
    return out


def _jobs(r: dict) -> list[dict]:
    out = []
    for j in (r.get("stops") or {}).get("jobs", {}).get("rows") or []:
        what = f"job {j['id']} ({j['kind']}: {j['title']})"
        facts = {"kind": j["kind"], "title": j["title"]}
        if j["state"] == "failed":
            out.append(cond(f"job-failed-{j['id']}", f"A job failed: {what}", j["why"], since=j["at"], source="jobs",
                            fix=[("job_retry", j["id"])], facts=facts))
        elif j["state"] == "running":
            out.append(cond(f"job-stuck-{j['id']}", f"A job is stuck: {what}",
                            f"running past the watchdog's longest limit, {j['limit_s'] / 3600:.0f} h", since=j["at"],
                            source="jobs", fix=[("job_cancel", j["id"])], facts=facts))
        else:
            out.append(cond(f"job-paused-{j['id']}", f"A job is paused: {what}", j["why"], since=j["at"], source="jobs",
                            fix=[("job_cancel", j["id"])], facts=facts))
    return out


def _deploy(r: dict) -> list[dict]:
    from harness import contention, owner_actions
    from harness import deploy as deploys
    d, now = r["deploy"], r["generated"]
    if d.get("error"):
        return []
    sha = next(iter(owner_actions._shas(r)), ("", ""))[0]
    now_btn = [("deploy_now", sha)] if sha else []
    out = []
    if d.get("failing"):
        last = d.get("last") or {}
        out.append(cond("deploy-failing", "Deploys are failing", f"{d['failing']} in a row, last {last.get('line') or last.get('outcome')}",
                        since=last.get("at"), source="deploy", fix=now_btn,
                        line=f"deploy failing: {d['failing']} in a row, last {last.get('line') or last.get('outcome')}"))
    tip = ((r.get("stops") or {}).get("tip") or {}).get("mark")
    if tip:
        out.append(cond("deploy-main-red", "Main's newest commit has no passing local-gate result",
                        f"{tip['sha'][:12]}: {tip['why']}", since=tip["since"], source="tip", fix=now_btn,
                        none="" if now_btn else "it clears when a main commit passes the gate and deploys"))
    unserved = ((r.get("stops") or {}).get("unserved") or {}).get("mark")
    if unserved and now - float(unserved["since"]) >= alert_policy.HOLD_S:
        out.append(cond("deploy-not-serving", "Main's newest commit passed the gate but no release serves it",
                        f"{unserved['sha'][:12]} merged {_age(unserved['since'], now)} ago", since=unserved["since"],
                        source="unserved", fix=now_btn,
                        none="" if now_btn else "it clears when a deploy of that commit finishes"))
    w = d.get("wait")
    if w and w.get("why") and w["waited"] >= contention.DEPLOY_ALERT_S:
        pause = [("queue_resume", "")] if w.get("pause") else []
        out.append(cond("deploy-blocked", "A deploy is blocked", deploys.blocked_line(w, now)[1], since=w["since"],
                        source="deploy", fix=pause + now_btn,
                        none="" if pause or now_btn else "it waits on the hold or the running job named, and starts once that ends"))
    return out


def _incumbent(r: dict) -> list[dict]:
    out = []
    for x in ((r.get("stops") or {}).get("incumbent") or {}).get("rows") or []:
        out.append(cond(f"incumbent-down-{x['lane']}", f"The {x['lane']} lane's incumbent fails on its own",
                        f"{x['runner']} answered none of its first cases measuring {x['pair']}: {x['why']}", since=x.get("at"),
                        source="measure", none="repair the runner; the next paired run that finishes in this lane clears it",
                        line=f"{x['lane']} incumbent {x['runner']} failed measuring {x['pair']}"))
    return out


def _gateway(r: dict) -> list[dict]:
    mark = ((r.get("stops") or {}).get("gateway") or {}).get("mark")
    if mark is None:
        return []
    return [cond("gateway-degraded", "The gateway serves no lane aliases",
                 f"it runs the base config: {mark.get('reason', '')}", since=mark.get("at"), source="gateway",
                 fix=[("unit_restart", "gateway")])]


def _router(r: dict) -> list[dict]:
    pending = ((r.get("stops") or {}).get("router") or {}).get("pending") or []
    if not pending:
        return []
    return [cond("router-stale", "The router's model list is stale", f"{len(pending)} listed with no file or not listed yet: "
                 + ", ".join(pending[:5]), source="router", alert=False, fix=[("router_relist", "")])]


def _confirm_pile(r: dict) -> list[dict]:
    rows = ((r.get("stops") or {}).get("confirms") or {}).get("rows") or []
    if not rows:
        return []
    return [cond("confirm-jobs-piled", "Held holdout wins have paused confirm jobs piled up",
                 f"{sum(x['paused'] for x in rows)} paused confirm jobs across {len(rows)} verdict(s): "
                 + ", ".join(f"{x['verdict']} ({x['paused']})" for x in rows[:6]), source="confirms", alert=False,
                 fix=[("confirm_cleanup", "")])]


def _reverify_stalled(r: dict) -> list[dict]:
    rows = ((r.get("stops") or {}).get("reverify") or {}).get("rows") or []
    return [cond(f"reverify-stalled-{x['lane']}", f"Reverify of {x['lane']} stopped: its cases gap did not close",
                 f"{x['times']} re-runs in a row were queued for \"{x['why']}\" and the gap is unchanged; no more are queued until it changes",
                 source="reverify", alert=False, none="soh reverify --lane " + x["lane"] + " --dry-run, soh incumbent-fill")
            for x in rows]


def _proposals(r: dict) -> list[dict]:
    rows = ((r.get("stops") or {}).get("proposals") or {}).get("rows") or []
    return [cond(f"holdout-source-{re.sub(r'[^a-z0-9]+', '-', x['source'].lower()).strip('-')}",
                 f"A {x['lane']} holdout case source passes all four screens", x["line"], source="proposals",
                 fix=[("holdout_pr", x["source"])], line=x["line"]) for x in rows]


def _paused_deploys(r: dict) -> list[dict]:
    row = next((x for x in (r.get("features") or {}).get("rows") or [] if x.get("kind") == "switch" and x.get("name") == "deploys"
                and x.get("state") == "paused"), None)
    if row is None:
        return []
    return [cond("deploys-paused", "Deploys are paused: none is queued", row["by"], since=row.get("since"), source="deploy",
                 fix=[("deploy_resume", "")])]


def _egress(r: dict) -> list[dict]:
    """A Needs-you line when Hugging Face stopped the day, and one per download window at the alert line. No button: the window rolls. #2245."""
    e = (r.get("stops") or {}).get("egress") or {}
    out = []
    if e.get("stopped"):
        out.append(cond("egress-stopped", "Fetching is stopped for the day", e["stopped"], source="egress",
                        none="it lifts at midnight; a quota warning means Hugging Face may block the account"))
    for w in e.get("windows") or []:
        if w.get("alert"):
            out.append(cond(f"egress-{w['name'].replace(' ', '')}", f"The {w['name']} download cap is {w['pct']}% used",
                            f"{w['used']:g} of {w['cap']:g} GiB; fetching waits at the cap", source="egress",
                            none="the window rolls; raise the cap with the knob only if Hugging Face allows"))
    return out


def _canary(r: dict) -> list[dict]:
    """A Needs-you line while the canary's last run missed, did not run or is stale: the loop's verdicts are not vouched for. #2317."""
    line = ((r.get("stops") or {}).get("canary") or {}).get("line") or ""
    title = "The canary did not run" if line.startswith("the canary did not run") else "The canary is failing"
    return [cond("canary-failing", title, line, source="canary",
                 none="fix what its receipt names; the weekly unit runs it again")] if line else []


def _gate(r: dict) -> list[dict]:
    rows = ((r.get("stops") or {}).get("gate") or {}).get("rows") or []
    if not rows:
        return []
    heads = ", ".join((x["head"][:8] or "a waiting pass") for x in rows)
    return [cond("gate-stranded", "A merge gate pass died", f"{len(rows)} verdict(s) stay pending with no pass running: {heads}",
                 source="gate", fix=[("gate_again", "")],
                 line=f"merge gate: pending with no pass running ({heads})")]


def _monit(r: dict) -> list[dict]:
    out = []
    for a in ((r.get("stops") or {}).get("monit") or {}).get("open") or []:
        svc, kind = str(a["service"]), a["kind"]
        if kind == "service" and svc.startswith(SERVICE_PREFIX):
            if _deploying(r):
                continue
            out.append(cond(f"service-{svc}", f"{svc.removeprefix('service_')} is not answering", a["description"] or "",
                            since=a["at"], source="monit", fix=[("unit_restart", svc.removeprefix("service_"))]))
        elif kind in MONIT_KINDS:
            out.append(cond(f"monit-{svc}", "Memory pressure is high" if kind == "memory" else f"{svc} needs attention",
                            a["description"] or "", since=a["at"], source="monit", facts={"kind": kind, "service": svc},
                            none="it clears when the load ends; GPU jobs and deploys wait for it" if kind == "memory"
                            else "free space on that volume, then it clears"))
    return out


def _machine(r: dict) -> list[dict]:
    s, mon, sv = r["store"], r["monitor"], r["services"]
    out = []
    if not s.get("up") and not s.get("error"):
        out.append(cond("store-down", "The store is down", s.get("why") or "unreachable", source="store",
                        line=f"store down: {s.get('why') or 'unreachable'}", none="the store runs as its own service; start it from the machine"))
    if mon.get("error"):
        out.append(cond("monit-unread", "Monit was not read", mon["error"], source="monitor", alert=False,
                        line=f"monitor not read: {mon['error']}"))
    elif not mon.get("running"):
        why = "; ".join(mon.get("problems") or ["no checks run"])
        out.append(cond("monit-down", "Monit is not running", why, source="monitor", line=f"monit is not running: {why}",
                        none="nothing watches the machine until `soh monitor install` runs on it"))
    out += [cond(f"check-{c['check']}", f"Check {c['check']} is {c['state']}", "", source="monitor",
                 line=f"check {c['check']} is {c['state']}", none="its monit check says so; it clears when the check passes") for c in mon.get("checks") or []
            if not c["ok"] and not (_deploying(r) and str(c["check"]).startswith(SERVICE_PREFIX))]
    out += [cond(f"unit-{x['name']}", f"The {x['name']} unit is down", x["by"], since=x.get("since"), source="features",
                 fix=[("unit_restart", x["name"])]) for x in (r.get("features") or {}).get("rows") or []
            if x["kind"] == "unit" and x["state"] == "broken"]
    out += [cond(f"node-{n['node']}", f"Node {n['node']} is down", f"out {n['down_s'] / 60:.0f} min in the last 24 h",
                 source="services", none="it is another machine: check its power and network",
                 line=f"node {n['node']} is down") for n in sv.get("nodes") or [] if n["down_now"]]
    lane = sv.get("lane") or {}
    if lane.get("generating") is False:
        why = lane.get("why") or lane.get("base") or ""
        out.append(cond("lane-cannot-generate", f"The {lane.get('lane')} lane cannot generate", why, source="services",
                        line=f"the {lane.get('lane')} lane cannot generate: {why}", none="the watchdog restarts the mlx unit"))
    return out


def conditions(r: dict) -> list[dict]:
    """Every condition that stops work in the gathered status `r`, oldest first; each from the source its CLI reads."""
    held = bool(_holds_of(r, "benchmarks"))
    out = (_machine(r) + _holds(r) + _queue(r) + _discovery(r, held) + _jobs(r) + _deploy(r) + _paused_deploys(r) + _confirm_pile(r) + _reverify_stalled(r) + _router(r) + _incumbent(r) + _runtimes(r) + _serving(r) + _capacity(r) + _watchdog(r) + _fseventsd(r) + _gateway(r) + _gate(r) + _egress(r) + _canary(r) + _proposals(r) + _monit(r) + _picks(r))
    out += [cond(f"unread-{k}", f"{k.capitalize()} was not read", r[k]["error"], source=k, alert=False,
                 line=f"{k} not read: {r[k]['error']}") for k in ("store", "queue", "deploy", "discovery", "services", "ratio",
                                                                  "timeline") if (r.get(k) or {}).get("error")]
    out += [cond(f"unread-{k}", f"{k.capitalize()} was not read", v["error"], source=k, alert=False,
                 line=f"{k} not read: {v['error']}") for k, v in (r.get("stops") or {}).items() if v.get("error")]
    return sorted(out, key=lambda c: (c["since"] is None, c["since"] or 0))


def _holds_of(r: dict, kind: str) -> list[dict]:
    return [h for h in ((r.get("stops") or {}).get("holds") or {}).get("rows") or [] if h["kind"] == kind]


def unread(r: dict) -> set[str]:
    """Condition sources this gather could not read: what they would show is not known to be gone."""
    return {k for k, v in {**r, **(r.get("stops") or {})}.items() if isinstance(v, dict) and (v.get("error") or v.get("why"))}


def state_path(home: Path | None = None) -> Path:
    from harness import monitor
    return monitor.state_dir(home) / STATE


def _load(home: Path | None) -> dict:
    """The sources and missed passes of the conditions last seen; {} only when no pass has written the file yet."""
    path = state_path(home)
    if not path.exists():
        return {}
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{path} is not readable JSON, so the Needs-you pass cannot tell what it already alerted: {exc}") from exc
    if not isinstance(got, dict):
        raise ValueError(f"{path} holds a {type(got).__name__}, not the dict of open conditions")
    return got


def sync(r: dict, home: Path | None = None, *, send=None) -> dict:
    """Alert each condition once as it begins and once as it clears; the monit alert log is the record of what is open.

    A condition whose source this gather could not read keeps its state, and one that vanishes clears only after
    CLEAR_PASSES passes in a row, so one odd read neither clears nor re-opens it."""
    from harness import monitor
    send = send or monitor.alert
    now = r["generated"]
    have = {c["key"]: c for c in conditions(r) if c["alert"]}
    opened = {str(a["service"]).removeprefix(SERVICE): a for a in monitor.still_open(monitor.alerts(0, home))
              if a.get("kind") == KIND and str(a.get("service")).startswith(SERVICE)}
    blind, kept = unread(r), _load(home)
    state, began, cleared = {}, [], []
    for key, c in have.items():
        state[key] = {"source": c["source"], "missed": 0}
        if key not in opened:
            since = {"MONIT_SINCE": str(c["since"])} if c["since"] else {}
            send(KIND, {"MONIT_SERVICE": SERVICE + key, "MONIT_EVENT": "began", "MONIT_DESCRIPTION": _text(c, now), **since},
                 home=home)
            began.append(key)
    for key, a in opened.items():
        if key in have:
            continue
        old = kept.get(key) or {}
        if old.get("source") in blind:
            state[key] = old
            continue
        missed = int(old.get("missed") or 0) + 1
        if missed < CLEAR_PASSES:
            state[key] = {"source": old.get("source"), "missed": missed}
            continue
        send(monitor.RECOVERED, {"MONIT_SERVICE": SERVICE + key, "MONIT_EVENT": "cleared",
                                 "MONIT_DESCRIPTION": f"{a.get('description') or key}: no longer stopped"}, home=home)
        cleared.append(key)
    path = state_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    atomic_file.replace(tmp, path)
    govern(r, home)
    return {"began": began, "cleared": cleared, "open": sorted(have), "at": now}


def govern(r: dict, home: Path | None = None, send=None) -> list[dict]:
    """The Discord posts this pass owes: an outage held past the hold, its reminders and recovery, the day's digest. #2310."""
    mon = (r.get("stops") or {}).get("monit") or {}
    found = [a for a in mon.get("open") or [] if a.get("kind") != KIND] + [
        a for a in monitor.still_open(monitor.alerts(0, home)) if a.get("kind") == KIND]
    return monitor.govern(found, r["generated"], complete="open" in mon and not mon.get("error"), home=home, send=send)


def _text(c: dict, now: float) -> str:
    since = f" since {time.strftime('%m-%d %H:%M', time.localtime(float(c['since'])))}" if c["since"] else ""
    fix = ("; press " + ", ".join(f["action"].replace("_", " ") for f in c["fix"]) + " on the status page") if c["fix"] else ""
    return f"{c['title']}{since}: {c['why']}{fix}"[:500]
