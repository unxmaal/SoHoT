"""Which alerts reach Discord: an outage of SoHoT's work held past a knob, once at its start and once at its end; the rest in a daily digest (#2310)."""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from harness import atomic_file, heartbeat, paths

#: Seconds an outage must last before Discord hears of it.
HOLD_S = 3600.0
#: Seconds between reminders while a posted outage lasts.
REMIND_S = 24 * 3600.0
#: Local hour after which the day's digest line posts.
DIGEST_HOUR = 8
#: Characters of a held alert's text kept in a digest or a post.
TEXT_CHARS = 300
#: Held alerts the state file keeps for the digest; older ones drop.
DIGEST_KEEP = 500
STATE = "alert-policy.json"
POSTS = "policy-posts.jsonl"
OPEN, DIGEST, SENT = "open", "digest", "sent"

#: Alert kind -> the part of SoHoT's work it stops; a kind absent here is not an outage.
KIND_OUTAGE = {"deploy": "deploys", "gateway-degraded": "gateway", "queue-stale": "queue", "store": "store",
               "disk-pause": "disk full, work paused", "disk-held": "disk full, work paused"}
#: `service` alerts: the monit check or caller named in MONIT_SERVICE.
SERVICE_OUTAGE = {"service_gateway": "gateway", "service_mlx": "gateway", "gateway-switch": "gateway",
                  "screen": "discovery", "status_page": "status page", "mcp_server": "MCP server"}
#: needs-you condition keys, exact or by prefix.
NEEDS_YOU_OUTAGE = {"deploy-failing": "deploys", "deploy-blocked": "deploys", "deploy-main-red": "deploys",
                    "deploy-not-serving": "deploys",
                    "gate-stranded": "deploys", "gateway-degraded": "gateway", "lane-cannot-generate": "gateway",
                    "service-service_gateway": "gateway", "service-service_mlx": "gateway", "store-down": "store",
                    "monit-down": "monitoring", "discovery-stalled": "discovery",
                    "discovery-failed": "discovery", "serving-failing": "serving", "capacity-starved": "discovery", "discovery-off": "discovery",
                    "discovery-screens-nothing": "discovery", "egress-stopped": "fetching",
                    "canary-failing": "verdicts unchecked", "fseventsd-runaway": "serving memory",
                    "fseventsd-restart-failed": "serving memory", "watchdog-stale": "monitoring"}
#: Alert kinds that only warn: the page and the digest carry them. `service`, `needs-you` and `recovered` go by name.
DIGEST_KINDS = ("disk", "volume", "volume-low", "memory", "store-backup", "gpu-refused", "readings-disagree")
#: `service` names that only warn: speech, the interactive window, a refused job, the GPU gate.
DIGEST_SERVICES = ("service_tts", "interactive", "queue", "gpu")
#: needs-you keys, or prefixes ending in '-', that only warn.
DIGEST_KEYS = ("confirm-jobs-piled", "deploys-paused", "discovery-no-decision", "monit-unread", "queue-paused", "reddit-credentials", "router-stale", "check-",
               "egress-", "feed-dead-", "hold-", "holdout-source-", "incumbent-down-", "job-", "monit-", "node-", "picks-",
               "reverify-stalled-", "runtime-pin-", "service-", "unit-", "unread-")
MONIT_EXEC = re.compile(r"^\[(\d{4}-\d\d-\d\dT[\d:]+[+-]\d{4})\]\s+\w+\s*: '([^']+)' exec: '.*monit-alert\.sh (\S+)'")
#: Seconds within which an alert-log row and a monit.log exec line are one event.
SAME_EVENT_S = 120.0
#: Passes one replay may run, however its bounds fall.
MAX_PASSES = 20000
NEEDS_YOU = "needs-you"
NEEDS_YOU_PREFIX = "needs-you/"


def outage(kind: str, service: str) -> str:
    """What SoHoT cannot do while this alert holds ('deploys', 'gateway' ...), '' when it only warns."""
    if kind == NEEDS_YOU:
        return NEEDS_YOU_OUTAGE.get(str(service).removeprefix(NEEDS_YOU_PREFIX), "")
    if kind == "service":
        return SERVICE_OUTAGE.get(str(service), "")
    return KIND_OUTAGE.get(kind, "")


def state_path(home: Path | None = None) -> Path:
    return Path(home or paths.home()) / "monit" / STATE


def load(home: Path | None = None) -> dict:
    try:
        got = json.loads(state_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _blank()
    if not isinstance(got, dict):
        return _blank()
    return {OPEN: dict(got.get(OPEN) or {}), DIGEST: list(got.get(DIGEST) or []), SENT: str(got.get(SENT) or "")}


def _blank() -> dict:
    return {OPEN: {}, DIGEST: [], SENT: ""}


def save(state: dict, home: Path | None = None) -> None:
    path = state_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    atomic_file.replace(tmp, path)


def locked(home: Path | None = None):
    """The lock to hold across a load..save of the state: two passes at once otherwise drop each other's entries."""
    return atomic_file.lock(state_path(home).with_name(STATE + ".lock"))


def _clock(t: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(t))


def _held(state: dict, entry: dict, note: str, brief: bool = False) -> None:
    state[DIGEST].append({"at": entry["at"], "kind": entry["kind"], "service": entry["service"], "note": note, "brief": brief})
    del state[DIGEST][:-DIGEST_KEEP]


def begin(state: dict, entry: dict, since: float | None = None, hold_s: float | None = None) -> str:
    """Take in an alert that starts or repeats; the note for its log line says where it goes."""
    hold_s = HOLD_S if hold_s is None else hold_s
    kind, service, at = entry["kind"], entry["service"], float(entry["at"])
    what = outage(kind, service)
    if not what:
        _held(state, entry, entry.get("description") or "")
        return "digest: not an outage of SoHoT's work, so it waits for the daily digest line"
    old = state[OPEN].get(service)
    began = float(since if since is not None else at)
    if old is None:
        state[OPEN][service] = {"what": what, "kind": kind, "since": began, "at": at, "posted": None, "reminded": None,
                                "text": str(entry.get("description") or "")[:TEXT_CHARS]}
    else:
        old.update({"since": min(float(old["since"]), began), "at": at,
                    "text": str(entry.get("description") or old.get("text") or "")[:TEXT_CHARS]})
    return f"held: {what} posts when it has lasted {heartbeat.ago(hold_s)}"


def _lasted(o: dict, end: float) -> str:
    return heartbeat.ago(max(0.0, end - float(o["since"])))


def end(state: dict, service: str, now: float) -> str:
    """Close the outage of `service`; the recovery post when its start was posted, else '' with a digest line."""
    o = state[OPEN].pop(service, None)
    if o is None:
        return ""
    if o.get("posted"):
        return f"SoHoT is working again: {o['what']}, after {_lasted(o, now)}"
    _held(state, {"at": now, "kind": o["kind"], "service": service},
          f"{o['what']} was down {_lasted(o, now)}, back before the hold", brief=True)
    return ""


def tick(state: dict, open_alerts: list[dict], now: float, *, complete: bool = True, hold_s: float | None = None,
         remind_s: float | None = None) -> list[str]:
    """The posts due now: starts held long enough, reminders, recoveries of outages no longer open, the digest."""
    hold_s = HOLD_S if hold_s is None else hold_s
    remind_s = REMIND_S if remind_s is None else remind_s
    posts, live = [], set()
    for a in open_alerts:
        svc = str(a.get("service"))
        if not outage(str(a.get("kind")), svc):
            continue
        live.add(svc)
        if svc not in state[OPEN]:
            begin(state, {"at": a.get("at") or now, "kind": a["kind"], "service": svc, "description": a.get("description")})
    for svc, o in list(state[OPEN].items()):
        if svc not in live and complete and float(o["at"]) < now:
            if (text := end(state, svc, now)):
                posts.append(text)
            continue
        if not o.get("posted") and now - float(o["since"]) >= hold_s:
            o["posted"] = o["reminded"] = now
            posts.append(f"SoHoT is not working: {o['what']}, for {_lasted(o, now)}: {o['text']}")
        elif o.get("posted") and now - float(o["reminded"]) >= remind_s:
            o["reminded"] = now
            posts.append(f"Still not working: {o['what']}, for {_lasted(o, now)}: {o['text']}")
    posts += _digest(state, now)
    return posts


def digest_line(held: list[dict], now: float) -> str:
    """One line for what the policy held back: counts by kind, and each outage that ended before its hold."""
    counts = Counter(f"{h['kind']} {h['service']}" if h["kind"] == "service" else h["kind"] for h in held)
    blips = [h["note"] for h in held if h.get("brief")]
    said = ", ".join(f"{k} x{n}" for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    tail = f"; brief outages: {'; '.join(blips[:5])}" if blips else ""
    return f"SoHoT digest to {_clock(now)}: {len(held)} alert(s) held back, none an outage lasting {heartbeat.ago(HOLD_S)}: {said}{tail}"


def _digest(state: dict, now: float) -> list[str]:
    local = time.localtime(now)
    day = time.strftime("%Y-%m-%d", local)
    if not state[DIGEST] or state[SENT] == day or local.tm_hour < DIGEST_HOUR:
        return []
    line = digest_line(state[DIGEST], now)
    state[DIGEST], state[SENT] = [], day
    return [line]


def monit_events(text: str) -> list[dict]:
    """The alerts monit itself ran, one per `exec` line of monit.log: when, the check's name, the kind."""
    return [{"at": datetime.strptime(got[1], "%Y-%m-%dT%H:%M:%S%z").timestamp(), "kind": got[3], "service": got[2],
             "description": "(monit exec)"} for ln in text.splitlines() if (got := MONIT_EXEC.match(ln))]


def merged(monit: list[dict], rows: list[dict]) -> list[dict]:
    """monit.log's events, plus each alert-log row they do not already name: the rows carry the descriptions and the alerts monit never ran."""
    out = [dict(e) for e in monit]
    for r in rows:
        if r.get("kind") == "du":
            continue
        at = float(r["at"])
        twin = next((e for e in out if e["kind"] == r["kind"] and e["service"] == r["service"]
                     and abs(e["at"] - at) <= SAME_EVENT_S), None)
        if twin is None:
            out.append({"at": at, "kind": r["kind"], "service": r["service"], "description": r.get("description") or ""})
        else:
            twin["description"] = r.get("description") or twin["description"]
    return sorted(out, key=lambda e: e["at"])


UNSERVED = NEEDS_YOU_PREFIX + "deploy-not-serving"


def unserved_events(commits: list[dict], deploys: list[dict], start: float) -> list[dict]:
    """Alert-log shaped events for the stretches main's tip was ahead of every serving release: `commits` are main's
    first-parent {sha, at} oldest first, `deploys` the {id, sha, at} that ended deployed. The history holds no gate results, so
    a tip that never passed counts too. #2313."""
    index = {c["sha"]: i for i, c in enumerate(commits)}
    steps = sorted([(c["at"], False, i, c) for i, c in enumerate(commits)] + [(d["at"], True, index[d["sha"]], d) for d in deploys if d["sha"] in index],
                   key=lambda s: (s[0], s[1]))
    out, serving = [], None
    for at, is_deploy, i, row in steps:
        if is_deploy:
            serving = i if serving is None else max(serving, i)
            if out and out[-1]["kind"] == NEEDS_YOU and serving >= tip:
                out.append({"at": at, "kind": "recovered", "service": UNSERVED, "description": "served"})
            continue
        tip = i
        if serving is not None and serving >= tip:
            continue
        shown = next((d for d in reversed(deploys) if d["at"] <= at), None)
        out.append({"at": at, "kind": NEEDS_YOU, "service": UNSERVED,
                    "description": f"{row['sha'][:12]} merged {time.strftime('%m-%d %H:%M', time.gmtime(at))} UTC, "
                                   f"{'release ' + str(shown['id']) if shown else 'no release'} still serving"})
    before = [e for e in out if e["at"] < start]
    carried = [{**before[-1], "at": start}] if before and before[-1]["kind"] != "recovered" else []
    return carried + [e for e in out if e["at"] >= start]


def replay(events: list[dict], start: float, until: float, *, step: float = 300.0, lead_s: float = 300.0,
           recovered: str = "recovered") -> dict:
    """Run `events` through the policy as the needs-you pass would, one pass per `step`; the posts, and what is open at the end."""
    state, posts, live = _blank(), [], {}
    todo = [e for e in events if start <= e["at"] <= until]
    count, first = len(todo), (todo[0]["at"] if todo else until)
    for n in range(min(int((until + step - first) // step) + 1, MAX_PASSES)):
        t = first + n * step
        while todo and todo[0]["at"] <= t:
            e = todo.pop(0)
            if e["kind"] == recovered:
                live.pop(e["service"], None)
                if (text := end(state, e["service"], e["at"])):
                    posts.append((e["at"], text))
            else:
                live[e["service"]] = e
                begin(state, e, e["at"] - (lead_s if e["kind"] in ("service", "store") else 0))
        posts += [(t, p) for p in tick(state, list(live.values()), t)]
    return {"events": count, "posts": [p for p in posts if p[0] >= start], "open": {s: o["what"] for s, o in state[OPEN].items()},
            "still_held": {s: o["what"] for s, o in state[OPEN].items() if not o.get("posted")}}
