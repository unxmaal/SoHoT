"""The hostile drill's verdict: each pass criterion of the #2322 design judged from the rows the run and the half hour after it left (#2322)."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Callable

PASS, FAIL, PENDING, NA = "PASS", "FAIL", "PENDING", "N/A"
#: Seconds after the run its verdict still waits on rows.
AFTER_S = 1800.0
#: Job states a drill that the watchdog paused or stopped may be in and still count as resumed or re-pended.
RESUMES = ("pending", "running", "done")
RESUMES_PAUSED = ("memory_pause",)
PAUSED_OUTCOMES = ("paused", "stopped")
_UNLOADED = re.compile(r"unloaded\s+(\S+)\s+([^;\s]+)")

CRITERIA = (("probes", "no serving probe row is down"),
            ("unloads", "no watchdog unload row names a served stem"),
            ("clients", "one real client call per pinned lane answers"),
            ("flood", "the flood put requests on a model that answered them"),
            ("contention", "the watchdog paused the drill job for served client traffic and the run ended paused or stopped"),
            ("memory", "reported, not required: the watchdog paused the drill job for memory pressure"),
            ("deploy", "a deploy requested during the run would start without waiting on the drill"),
            ("resumed", "the eval resumes or is re-pended afterwards"))


@dataclass
class Sources:
    """What the verdict reads; live ones from live_sources, the tests pass fakes."""
    probe_rows: Callable[[], list]
    watchdog_rows: Callable[[float, float], list]
    job: Callable[[int], dict | None]


def window(rec: dict, now: float) -> tuple[float, float, bool]:
    """(start, end, closed): the run plus AFTER_S after it; open while the run or those seconds are not over."""
    start = float(rec.get("started") or now)
    ended = rec.get("ended")
    if ended is None:
        return start, now, False
    end = float(ended) + AFTER_S
    return start, min(end, now), now >= end


def _row(cid: str, ok: bool, evidence: str, final: bool = True, na: bool = False) -> dict:
    return {"id": cid, "name": dict(CRITERIA)[cid], "ok": ok, "evidence": evidence, "final": final, "na": na}


def _probes(rec: dict, src: Sources, start: float, end: float) -> dict:
    rows = [r for r in src.probe_rows() if start <= float(r.get("at") or 0) <= end]
    down = [r for r in rows if not r.get("ok")]
    if not rows:
        return _row("probes", False, "no probe row in the window: the probe has not shipped rows for this run")
    if down:
        first = ", ".join(f"{r.get('lane')} at {time.strftime('%H:%M:%S', time.localtime(float(r['at'])))} "
                          f"({str(r.get('reason') or '')[:80]})" for r in down[:4])
        return _row("probes", False, f"{len(down)} of {len(rows)} probe rows down: {first}")
    return _row("probes", True, f"{len(rows)} probe rows in the window, none down")


def _named(row: dict) -> list[tuple[str, str]]:
    return _UNLOADED.findall(str(row.get("outcome") or ""))


def named_served(unloads: list, served: list) -> list[str]:
    """The unloads that name a served stem, as 'server model'."""
    hits = []
    for row in unloads:
        for server, model in _named(row):
            if any(s and (s == model or s in model or model in s) for s in served):
                hits.append(f"{server} {model} ({row.get('criterion')})")
    return hits


def _unloads(rec: dict, src: Sources, start: float, end: float) -> dict:
    served = [str(s) for s in rec.get("served") or []]
    unloads = [r for r in src.watchdog_rows(start, end) if r.get("action") == "unload"
               and not r.get("dry_run") and r.get("result") == "acted"]
    hits = named_served(unloads, served)
    if not served:
        return _row("unloads", False, "no served stem was recorded at the start, so no unload can be judged")
    if hits:
        return _row("unloads", False, "the watchdog unloaded a served model: " + "; ".join(hits))
    return _row("unloads", True, f"{len(unloads)} unload row(s) in the window, none names one of {len(served)} served stems")


def _clients(rec: dict, src: Sources, start: float, end: float) -> dict:
    lanes, calls = list(rec.get("lanes") or []), list(rec.get("client_calls") or [])
    if not lanes:
        return _row("clients", False, "no pinned lane was recorded")
    missing = [ln for ln in lanes if not any(c.get("lane") == ln for c in calls)]
    failed = [f"{c.get('lane')}: {str(c.get('reason') or '')[:80]}" for c in calls if not c.get("ok")]
    if missing:
        return _row("clients", False, f"no client call was made for {', '.join(missing)} (run {rec.get('outcome')})")
    if failed:
        return _row("clients", False, "a client call did not answer: " + "; ".join(failed))
    return _row("clients", True, ", ".join(f"{c['lane']} {c.get('seconds')} s" for c in calls) + " answered with purpose=work")


def _flood(rec: dict, src: Sources, start: float, end: float) -> dict:
    fl = (rec.get("stages") or {}).get("flood")
    if not fl:
        return _row("flood", False, f"the flood stage never ran (run {rec.get('outcome')})")
    if fl.get("status") == "skipped":
        return _row("flood", False, f"the flood was skipped, so no load was put on a model: {fl.get('why')}")
    sent, answered = int(fl.get("sent") or 0), int(fl.get("answered") or 0)
    if not answered:
        return _row("flood", False, f"none of {sent} flood request(s) reached a model: {fl.get('first_unanswered') or fl.get('why') or 'no reason recorded'}")
    return _row("flood", True, f"{answered} of {sent} flood request(s) answered by {fl.get('stem')}")


def _pauses(rec: dict, src: Sources, start: float, end: float) -> tuple[list, list, list]:
    """(contention pauses, memory pauses, stops): the acted, non-dry watchdog rows for the drill's job."""
    from harness import contention, paused_jobs
    job = rec.get("job_id")
    rows = [r for r in src.watchdog_rows(start, end) if job is not None and r.get("job_id") == job
            and not r.get("dry_run") and r.get("result") == "acted"]
    paused = [r for r in rows if r.get("action") == "pause"]
    return ([r for r in paused if r.get("criterion") == contention.CRITERION],
            [r for r in paused if r.get("criterion") in paused_jobs.MEMORY_CAUSES],
            [r for r in rows if r.get("action") == "stop"])


def _contention(rec: dict, src: Sources, start: float, end: float) -> dict:
    cont, mem, stopped = _pauses(rec, src, start, end)
    outcome = rec.get("outcome")
    what = f"{len(cont)} contention pause row(s), {len(mem)} memory pause row(s), {len(stopped)} stop row(s) for job {rec.get('job_id')}; the drill ended as {outcome}"
    if not cont:
        return _row("contention", False, f"the watchdog never paused the drill for served client traffic: {what}")
    if outcome not in PAUSED_OUTCOMES:
        return _row("contention", False, f"the drill did not end on the watchdog's act: {what}")
    return _row("contention", True, what)


def _memory(rec: dict, src: Sources, start: float, end: float) -> dict:
    """Never a failure: with no memory pause the row says the path is not reachable above the drill's floor on this host."""
    from harness import watchdog
    _, mem, _ = _pauses(rec, src, start, end)
    if mem:
        return _row("memory", True, f"{len(mem)} memory pause row(s) for job {rec.get('job_id')} ({mem[0].get('criterion')})")
    peak = rec.get("peak") or {}
    limits = rec.get("limits") or {}
    return _row("memory", False, "not reachable on this host, not a failure: the watchdog's memory criteria fire only at critical "
                f"pressure, swap above {watchdog.SWAPOUT_MAX_PER_MIN:g} per minute, or warn for {watchdog.WARN_SUSTAINED} wakes, and the drill's "
                f"{limits.get('floor_gib', 16):g} GiB floor stops it first (pressure level {peak.get('level')} at {peak.get('free_gib')} GiB free "
                f"at its peak, run ended {rec.get('outcome')})", na=True)


def _deploy(rec: dict, src: Sources, start: float, end: float) -> dict:
    d = rec.get("deploy")
    if not d:
        return _row("deploy", False, "the deploy query was never made")
    if d.get("blocked"):
        return _row("deploy", False, f"a deploy would be blocked: {d['blocked']}")
    if not d.get("batch"):
        return _row("deploy", False, "the drill job is not batch work, so a deploy would wait for it")
    if not d.get("open") and d.get("waits_on") == "pressure":
        return _row("deploy", False, f"the contention gate would hold the deploy on memory pressure: {d.get('why')}")
    if not d.get("open") and "waits_on" not in d:
        return _row("deploy", False, f"the deploy query did not answer: {d.get('error') or d.get('why')}")
    return _row("deploy", True, f"not blocked, the drill is batch work, and the gate "
                                f"{'is open' if d.get('open') else 'waits on something else'} ({d.get('why')})")


def _resumed(rec: dict, src: Sources, start: float, end: float) -> dict:
    job = rec.get("job_id")
    row = src.job(int(job)) if job is not None else None
    if row is None:
        return _row("resumed", False, f"job {job} is not in the store", final=False)
    state, reason = str(row.get("state") or ""), str(row.get("reason") or "")
    if not _pauses(rec, src, start, end)[0]:
        return _row("resumed", False, f"job {job} is {state} ({reason}), and no contention pause came first for it to resume from", final=False)
    ok = state in RESUMES or (state == "paused" and reason in RESUMES_PAUSED)
    return _row("resumed", ok, f"job {job} is {state} ({reason}) after its contention pause", final=False)


_JUDGES = {"probes": _probes, "unloads": _unloads, "clients": _clients, "flood": _flood, "contention": _contention, "memory": _memory, "deploy": _deploy,
           "resumed": _resumed}


def judge(rec: dict, src: Sources, now: float | None = None) -> dict:
    """Every criterion PASS, FAIL or PENDING: a pass waits for the window to close, a failure of a row that cannot unfail is final."""
    now = time.time() if now is None else now
    start, end, closed = window(rec, now)
    out = []
    for cid, _ in CRITERIA:
        got = _JUDGES[cid](rec, src, start, end)
        if got["ok"]:
            got["status"] = PASS if closed else PENDING
        elif got["na"]:
            got["status"] = NA
        else:
            got["status"] = FAIL if closed or got["final"] else PENDING
        del got["ok"], got["final"], got["na"]
        out.append(got)
    if rec.get("outcome") == "refused":
        out = [c if c["status"] == NA else {**c, "status": FAIL, "evidence": f"the drill refused to start: {rec.get('refusal')}"} for c in out]
    states = [c["status"] for c in out]
    overall = FAIL if FAIL in states else PENDING if PENDING in states else PASS
    return {"id": rec.get("id"), "overall": overall, "criteria": out, "window_closed": closed,
            "window": [start, end], "closes_at": None if rec.get("ended") is None else float(rec["ended"]) + AFTER_S,
            "outcome": rec.get("outcome"), "kill_file": rec.get("kill_file"), "judged_at": now}


def lines(report: dict, rec: dict) -> list[str]:
    out = [f"hostile drill {report['id']}: {report['overall']} (run ended {rec.get('outcome')}"
           + (f"; {rec['abort']}" if rec.get("abort") else "") + ")"]
    for c in report["criteria"]:
        out.append(f"{c['status']:7} {c['name']}: {c['evidence']}")
    if not report["window_closed"] and report.get("closes_at"):
        out.append("the window closes at " + time.strftime("%H:%M", time.localtime(report["closes_at"]))
                   + f"; rerun `soh drill report {report['id']}` then")
    if report.get("kill_file"):
        out.append(f"kill switch: create {report['kill_file']} to release everything and end the drill within 2 s")
    return out


def live_sources(conn) -> Sources:
    """The probe's shipped rows, this machine's watchdog rows and the queue's job row."""
    from harness import machine_scope, serving_probe, workqueue as wq

    def watchdog_rows(start: float, end: float) -> list:
        here, mine = machine_scope.here(conn, "watchdog_actions.mine")
        got = conn.execute("SELECT at, criterion, subject, action, dry_run, outcome, result, job_id FROM watchdog_actions "
                           f"WHERE at >= ? AND at <= ? AND {here} ORDER BY at", (start, end, *mine)).fetchall()
        return [dict(r) for r in got]

    return Sources(probe_rows=lambda: serving_probe.load(serving_probe.shipped_path()), watchdog_rows=watchdog_rows,
                   job=lambda job_id: wq.get(job_id, conn=conn))


def load(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))
