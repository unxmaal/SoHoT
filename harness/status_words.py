"""The status page's plain-English words: the verdict, what is broken for users, what the owner decides, what the machine does (#2464)."""
from __future__ import annotations

import re
import time

USERS, OWNER, MACHINE = "users", "owner", "machine"
TIER_NAME = {0: "broken for users", 1: "work stopped", 2: "needs a fix", 3: "optional"}
_ISSUE = re.compile(r"^#\d+\s+")
_CYCLE = re.compile(r"\s*\(cycle \d+\)")


def _clock(t) -> str:
    return time.strftime("%H:%M", time.localtime(float(t))) if t else ""


def _day(t) -> str:
    return time.strftime("%a %H:%M", time.localtime(float(t))) if t else ""


def _plural(n: int, one: str, many: str = "") -> str:
    return f"{n} {one}" if n == 1 else f"{n} {many or one + 's'}"


def job_words(kind, title) -> str:
    """A queued job's title with its ids, cycle numbers and model specs left out."""
    t = _CYCLE.sub("", _ISSUE.sub("", str(title or "").strip()))
    if t.startswith("discover "):
        return f"Discovery step: {t.removeprefix('discover ').strip() or 'run'}"
    m = re.match(r"reverify (\w+)", t)
    if m:
        return f"Re-checking the {m.group(1)} lane's current best model"
    if t.startswith("weekly canary"):
        return "The weekly health check"
    t = re.sub(r"\s+\S*[\w-]+[:/][\w.:/-]+", "", t).strip()
    return t[:80] or str(kind or "A job")


def _tail(c: dict, prefix: str) -> str:
    return c["key"].removeprefix(prefix)


def _pin(c: dict):
    f = c.get("facts") or {}
    runtime, version = f.get("runtime") or _tail(c, "runtime-pin-"), f.get("version") or "the new version"
    what = f"A newer {runtime} release ({version}) is ready; the repo still pins {f.get('pin') or 'an older one'}."
    why = ("Every current model was re-checked and still works on it, so the move is safe. "
           "It keeps the library current and unblocks any waiting model that needs it.")
    act = (f"In {f['file']}, set {f['name']} to {version}, regenerate the model-type snapshot, and merge it." if f.get("file")
           else c.get("none") or "Move the pin in the repo.")
    return what, why, act


def _watchdog_stale(c: dict):
    f = c.get("facts") or {}
    began = f.get("started")
    return ("The watchdog has not completed a run for a while.",
            "Nothing is watching the machine: hung jobs, lane outages and memory growth go unnoticed until it runs again.",
            (f"A run is stuck (pid {f.get('pid')}); the log under logs/watchdog.log shows where once it passes its deadline. "
             if began and f.get("pid") else "")
            + "If no run is stuck, check that the watchdog unit is loaded with scripts/launchd.sh status.")


def _fseventsd(c: dict):
    f = c.get("facts") or {}
    pid = f.get("pid") or "<pid>"
    return (f"The macOS file-event daemon (fseventsd, pid {pid}) is holding {f.get('gib', '?')} GiB of memory and has not stopped growing.",
            "It starves the machine of memory for serving, and a restart is the only recovery; the restart erases its event history.",
            f"Save the evidence first: sudo ls -laT /System/Volumes/Data/.fseventsd and sudo sample {pid} 5. "
            f"Then run sudo kill -TERM {pid}. launchctl kickstart -k is refused by SIP. "
            "To have it restarted automatically from now on, run sudo scripts/fseventsd-restart-install.sh once.")


def _fseventsd_restart_failed(c: dict):
    f = c.get("facts") or {}
    pid = f.get("pid") or "<pid>"
    return (f"The automatic restart of the macOS file-event daemon (fseventsd, pid {pid}, {f.get('gib', '?')} GiB) did not complete: {c.get('why') or 'no reason recorded'}.",
            "The daemon keeps growing and starves the machine of memory for serving.",
            f"Read the last line of the restarter's action log and the evidence it saved{', in ' + f['evidence'] if f.get('evidence') else ''}. "
            f"Then run sudo kill -TERM {pid}, and sudo kill -KILL {pid} if it is still there after 10 seconds.")


def _incumbent(c: dict):
    lane = _tail(c, "incumbent-down-")
    return (f"The model currently serving the {lane} lane failed every test case it was given while a challenger was being measured.",
            f"No challenger for the {lane} lane can be judged until its current model answers, so this lane cannot improve.",
            f"Repair the {lane} lane's model runner; the next measurement that finishes in this lane clears this.")


def _job(c: dict, verb: str, why: str, act: str):
    f = c.get("facts") or {}
    return f"{verb} {job_words(f.get('kind'), f.get('title') or c['title'])}.", why, act


def _monit(c: dict):
    f = c.get("facts") or {}
    what = "Memory pressure is high on the machine." if f.get("kind") == "memory" else f"A disk volume ({f.get('service') or 'unnamed'}) is short of space."
    return what, "GPU jobs and deploys wait while it lasts.", "Nothing to do for memory: it clears when the load ends. For a disk volume, free space on it."


def _service(c: dict):
    name = _tail(c, "service-").removeprefix("service_")
    return (f"The {name} service is not answering.", "Anything that depends on it fails until it answers again.",
            "The watchdog tries to restart it; if it stays down, restart it on the machine.")


def _unit(c: dict):
    name = _tail(c, "unit-")
    return (f"The {name} background service is down.", "The work it does is not happening.", "")


def _egress(c: dict):
    if c["key"] == "egress-stopped":
        return ("Model downloads are stopped for the rest of the day.",
                "Hugging Face limits how much one account can download, and going over risks the account being blocked.",
                "Nothing to do: downloads resume at midnight.")
    win = _tail(c, "egress-")
    return (f"Model downloads have used most of the {win} allowance.", "Past the limit, downloads stop for the day.",
            "Nothing to do now; the window rolls over by itself.")


def _queue_paused(c: dict):
    stuck = "stuck" in c["title"]
    return ("A deploy paused the job queue and its process is gone, so the pause never lifted." if stuck
            else "The job queue is paused, so no new job starts.",
            "Measurements, discovery and deploys all wait behind the queue.", "")


def _discovery(c: dict):
    k = c["key"]
    if k == "discovery-stalled":
        return ("The discovery loop has stopped making progress.", "No new models are found or measured while it is stuck.", "")
    if k == "discovery-failed":
        return ("The last discovery run ended with an error.", "No new models are found or measured until it runs again.", "")
    if k == "discovery-off":
        return ("Discovery has not run when it should have.", "No new models are found or measured until it runs.", "")
    if k == "discovery-screens-nothing":
        return ("Discovery has stopped screening new models.", "Candidates are piling up unexamined.", "")
    return ("Discovery is finding models but reaching no verdict on any.",
            "Candidates are measured but none can be adopted or rejected, so no lane improves.",
            "Run 'soh lane-gate status' and 'soh funnel' on the machine to see what holds them.")


def _deploy(c: dict):
    k = c["key"]
    if k == "deploy-failing":
        return ("Recent deploys have failed.", "Fixes already merged are not reaching the running system.", "")
    if k == "deploy-main-red":
        return ("The newest merged code has not passed the local tests.", "It is not deployed until a passing result exists.", "")
    if k == "deploy-not-serving":
        return ("The newest merged code passed its tests but is not running yet.", "The running system is behind the repo.", "")
    return ("A deploy is waiting and cannot start.", "The running system stays on the older release meanwhile.", "")


def _generic(c: dict):
    return c["title"], "", ""


#: prefix -> (role, tier, words). First match wins; a role of None takes OWNER when a button or pairs exist, else MACHINE.
RULES = (
    ("serving-failing", USERS, 0, lambda c: (
        "Some lanes are failing the serving probe: " + ", ".join((c.get("facts") or {}).get("lanes") or ["unknown"]) + ".","Anything asking those lanes gets an error instead of an answer.",
        "The probe retries by itself; if it stays red, restart the model server on the machine.")),
    ("lane-cannot-generate", USERS, 0, lambda c: (
        c["title"].replace("cannot generate", "cannot produce text") + ".", "Requests to that lane fail.",
        "The watchdog restarts the model server by itself.")),
    ("gateway-degraded", USERS, 0, lambda c: ("The gateway is up but serves no lane names.", "Clients that ask for a lane by name fail.", "")),
    ("store-down", USERS, 0, lambda c: ("The memory store is down.", "Nothing can be recorded or read until it is back.",
                                        "Start the store service on the machine.")),
    ("service-", USERS, 0, _service),
    ("monit-down", OWNER, 1, lambda c: ("The watchdog is not running.", "Nothing is watching the machine, so problems go unnoticed.",
                                        "Run 'soh monitor install' on the machine.")),
    ("monit-unread", MACHINE, 2, lambda c: ("The watchdog could not be read.", "Its checks are not shown here.", "")),
    ("monit-", MACHINE, 1, _monit),
    ("check-", MACHINE, 1, lambda c: (f"The health check '{_tail(c, 'check-')}' is failing.", "The watchdog flags it until it passes.",
                                      "Nothing to do unless it stays red for a day.")),
    ("queue-paused", None, 1, _queue_paused),
    ("hold-", None, 1, lambda c: (c["title"] + ".", "Work of that kind waits until the hold is lifted.", "")),
    ("capacity-starved", MACHINE, 1, lambda c: ("Model tests have no memory left over while serving.",
                                               "Measurements wait until serving frees memory.", "Nothing to do: it clears by itself.")),
    ("watchdog-stale", OWNER, 1, _watchdog_stale),
    ("fseventsd-runaway", OWNER, 1, _fseventsd),
    ("fseventsd-restart-failed", OWNER, 1, _fseventsd_restart_failed),
    ("unit-", None, 1, _unit),
    ("node-", OWNER, 1, lambda c: (f"The machine '{_tail(c, 'node-')}' is down.", "Work sent to it fails or waits.",
                                   "Check that machine's power and network.")),
    ("deploy-", None, 1, _deploy),
    ("deploys-paused", None, 1, lambda c: ("Deploys are paused and none is queued.", "New code is not reaching the running system.", "")),
    ("discovery-no-decision", OWNER, 2, _discovery),
    ("discovery-", None, 1, _discovery),
    ("gate-stranded", None, 1, lambda c: ("A merge check died and left results pending.", "The affected changes cannot merge.", "")),
    ("router-stale", None, 1, lambda c: ("The router's model list is out of date.", "Some listed models are missing or unlisted.", "")),
    ("confirm-jobs-piled", None, 1, lambda c: ("Confirmation jobs are piling up while paused.", "Winning models cannot be adopted.", "")),
    ("reverify-stalled-", OWNER, 2, lambda c: (
        f"Re-checking the {_tail(c, 'reverify-stalled-')} lane stopped because its test cases were not completed.",
        "The lane's current model is not being re-validated.", c.get("none") or "")),
    ("job-failed-", None, 2, lambda c: _job(c, "A queued job failed:", "Its result is missing.", "")),
    ("job-stuck-", None, 1, lambda c: _job(c, "A queued job is stuck:", "It holds the machine while doing nothing.", "")),
    ("job-paused-", None, 1, lambda c: _job(c, "A queued job is paused:", "It is not finishing.", "")),
    ("incumbent-down-", OWNER, 2, _incumbent),
    ("holdout-source-", OWNER, 2, lambda c: ("A source of test cases is unusable.", "Measurements that need it cannot run.", c.get("none") or "")),
    ("canary-failing", MACHINE, 2, lambda c: ("The weekly health check did not run.", "It is the check that proves the pipeline works end to end.",
                                              "Nothing to do: the weekly schedule runs it again.")),
    ("feed-dead-", OWNER, 2, lambda c: (f"The discovery source '{_tail(c, 'feed-dead-')}' keeps failing.", "No new models come from it.",
                                       "Fix its address in harness/feeds.py, or retire it there.")),
    ("picks-", OWNER, 2, lambda c: (c["title"] + ".", "A model that won its test cannot be adopted until you choose.",
                                    "Choose the better output of each pair below.")),
    ("egress-", MACHINE, 2, _egress),
    ("runtime-pin-", OWNER, 3, _pin),
    ("reddit-credentials", OWNER, 3, lambda c: (
        "Reddit sources are off.", "Discovery reads fewer places for new models.",
        "Register a 'script' app at reddit.com/prefs/apps, then save its client id and secret in secrets/reddit.json "
        "under the SoHoT home (mode 600).")),
    ("unread-", MACHINE, 2, lambda c: (f"The {_tail(c, 'unread-')} section could not be read.", "Its problems, if any, are not shown here.",
                                       "Nothing to do unless it stays unread.")),
)


def classify(c: dict) -> dict:
    """One needs-you condition as plain words: its role, rank tier, what happened, why it matters, what to do."""
    hit = next((x for x in RULES if c["key"].startswith(x[0])), None)
    role, tier, fn = (hit[1], hit[2], hit[3]) if hit else (None, 2, _generic)
    buttons = bool(c.get("fix")) or c.get("pairs") is not None
    if role is None:
        role = OWNER if buttons else MACHINE
    what, why, act = fn(c)
    if not act and c.get("none"):
        act = c["none"][:1].upper() + c["none"][1:] + "."
    from harness import owner_actions
    names = [owner_actions.BY_NAME[f["action"]].label for f in c.get("fix") or [] if f["action"] in owner_actions.BY_NAME]
    press = " and ".join(f"'{n}'" for n in names)
    if press:
        act = f"Press {press} below." + (f" {act}" if act and role != OWNER else "")
    return {"key": c["key"], "role": role, "tier": tier, "since": c.get("since"), "what": what.strip(),
            "why": why.strip() or "It stops some work until it clears.", "action": act.strip() or "Nothing to do: it clears when its cause does.",
            "buttons": buttons, "details": {"title": c["title"], "raw": c.get("why") or "", "hint": c.get("none") or "",
                                            "source": c.get("source") or "", "line": c.get("line") or ""}}


def ranked(items: list[dict]) -> list[dict]:
    """Worst first: user-facing, then stopped work, then fixes, then optional; the older stop first within a tier."""
    return sorted(items, key=lambda i: (i["tier"], float(i["since"]) if i["since"] else float("inf")))


def verdict(users: int, owner: int, machine: int) -> tuple[str, str]:
    """The header's state and sentence from the three counts, the only place that wording lives."""
    if users:
        more = f" {_plural(owner, 'other thing needs', 'other things need')} you." if owner else ""
        return "bad", f"Something is broken for users right now.{more}"
    if owner:
        return "warn", f"{_plural(owner, 'thing needs', 'things need')} you. Nothing is broken for users."
    if machine:
        return "ok", "Nothing needs you. " + ("1 stop clears on its own." if machine == 1 else f"{machine} stops clear on their own.")
    return "ok", "All clear. Nothing is stopped."


def _running(disc: dict) -> str:
    m = re.search(r"running: (\w+), step (\d+) of (\d+)", disc.get("line") or "")
    if not m:
        return "Discovery is running."
    return f"Discovery is running its {m.group(1)} step ({m.group(2)} of {m.group(3)}), started {_clock(disc.get('started'))}."


def now_next(r: dict) -> dict:
    """What the machine is doing now and what comes next, in plain lines."""
    q, d, dep = r.get("queue") or {}, r.get("discovery") or {}, r.get("deploy") or {}
    doing, nxt = [], []
    if q.get("paused"):
        doing.append("The job queue is paused: no new job starts.")
    for j in q.get("running") or []:
        words = job_words(j.get("kind"), j.get("title"))
        if words.startswith("Discovery step") and d.get("status") == "running":
            doing.append(_running(d))
        else:
            doing.append(f"{words}, started {_clock(j.get('started_at'))}.")
    if not q.get("running") and d.get("status") == "running":
        doing.append(_running(d))
    if dep.get("in_progress"):
        doing.append("A deploy is in progress.")
    if not doing:
        doing.append("Nothing is running right now.")
    waiting = q.get("waiting") or []
    for i, j in enumerate(waiting[:3]):
        wait = j.get("age_s") or 0
        waited = f"{round(wait / 60)} min" if wait < 3600 else f"{wait / 3600:.0f} h"
        nxt.append(f"{'Up next' if i == 0 else 'Then'}: {job_words(j.get('kind'), j.get('title'))} (waiting {waited}).")
    if len(waiting) > 3 or (q.get("pending") or 0) > 3:
        nxt.append(f"{_plural(max(len(waiting), q.get('pending') or 0) - 3, 'more job waits', 'more jobs wait')} behind those.")
    if d.get("next"):
        nxt.append(f"Discovery runs again around {_day(d['next'])}.")
    if (dep.get("wait") or {}).get("since"):
        nxt.append("A new release is waiting to deploy; it starts at the next check.")
    elif not dep.get("blocked") and not dep.get("error"):
        nxt.append("The next deploy starts at the next check after new code passes its tests.")
    return {"now": doing, "next": nxt}


def summary(r: dict, now: float | None = None) -> dict:
    """The page's top, whole: verdict, items by role and the machine's now and next. The JSON carries it, the HTML draws it."""
    items = [classify(c) for c in r.get("needs_you") or []]
    by = {role: ranked([i for i in items if i["role"] == role]) for role in (USERS, OWNER, MACHINE)}
    state, text = verdict(len(by[USERS]), len(by[OWNER]), len(by[MACHINE]))
    return {"state": state, "headline": text, "counts": {k: len(v) for k, v in by.items()}, **by, **now_next(r)}


SHOWN = 3
_STAGE = {"sweep": "searching the sources", "inspect": "checking candidates", "rank": "ranking", "fetch": "downloading",
          "screen": "the quick screen", "measure": "the full measurement", "adopt": "adopting winners"}


def _ago(t, now: float) -> str:
    from harness.status_view import ago
    return ago(t, now)


def _names(items, noun: str = "") -> str:
    """Up to SHOWN names, then a count; the whole list belongs in a details expander."""
    items = [str(x) for x in items]
    out = ", ".join(items[:SHOWN])
    return out + (f" and {len(items) - SHOWN} more" if len(items) > SHOWN else "") + (f" {noun}" if noun and items else "")


def _lane(name) -> str:
    name = str(name) or "?"
    return name.upper() if len(name) <= 3 and name != "web" else name.capitalize()


def wip_words(rows: list) -> dict:
    """Per lane: how many models wait for a full measurement against the lane's limit, and what that blocks."""
    lines, listed = [], []
    for w in rows or []:
        lane, used, limit, names = w["lane"], w["used"], w["limit"], w.get("names") or []
        if w.get("closed"):
            text = f"{_lane(lane)}: closed, so no new models are measured here."
        elif used >= limit:
            text = (f"{_lane(lane)}: {_plural(used, 'model is', 'models are')} waiting for a full measurement (limit {limit}), "
                    f"so no new {lane} models are being screened.")
        elif used:
            text = f"{_lane(lane)}: {_plural(used, 'model is', 'models are')} waiting for a full measurement (limit {limit}); more can be screened."
        else:
            text = f"{_lane(lane)}: nothing is waiting for a full measurement; new models can be screened."
        lines.append({"lane": lane, "full": used >= limit and not w.get("closed"), "text": text, "count": len(names)})
        if names:
            listed.append(f"{lane}: " + ", ".join(names))
    return {"title": "Models waiting for a full measurement", "lines": lines,
            "details": ["Per-lane limit: measure_wip. A lane at its limit takes no new screens until a measurement finishes.", *listed]}


def flow_words(fl: dict) -> dict:
    """Where the discovery funnel is stuck and how fast measuring finishes, from the node counts."""
    if not fl or fl.get("error"):
        return {"lead": [], "stuck": [], "details": []}
    nodes = fl.get("nodes") or []
    days = max((fl.get("until") or 0) - (fl.get("since") or 0), 0) / 86400
    stuck = [next((n["name"] for n in nodes if n["in"] and not n["out"]), None)]
    stuck = [x for x in stuck if x]
    lead = []
    for n in nodes:
        if n["name"] in stuck:
            lead.append(f"Nothing got through {_STAGE.get(n['name'], n['name'])} in the last {days:.0f} days: "
                        f"{_plural(n['in'], 'model went', 'models went')} in and none came out.")
    if not stuck and nodes:
        lead.append(f"Models are moving through every step (last {days:.0f} days).")
    meas = next((n for n in nodes if n["name"] == "measure"), None)
    if meas and days:
        rate = meas["out"] / days
        lead.append(f"Full measurements finish about {rate:.1f} a day." if rate >= 0.05 else "No full measurement has finished.")
    return {"lead": lead, "stuck": stuck, "details": [f"{n['name']}: {n['in']} in, {n['out']} out" for n in nodes]}


def leak_words(lk: dict) -> str:
    n, key = lk.get("n") or 0, lk.get("key")
    if key == "deleted":
        return (f"{n:.1f} GiB was downloaded and then deleted for nothing; {lk.get('undecided_gib', 0):.1f} GiB of it before the model was judged, "
                f"{lk.get('again_gib', 0):.1f} GiB was fetched again later.")
    if key == "evicted":
        return f"{_plural(n, 'model had', 'models had')} its files deleted while it still waited for a full measurement."
    if key == "backlog":
        return f"{_plural(n, 'screened model waits', 'screened models wait')} for a full measurement."
    if key == "power":
        return f"{_plural(n, 'measurement started', 'measurements started')} with too few test cases to tell models apart."
    if key == "refetched":
        return f"{n:.1f} GiB was downloaded a second time within a day, which Hugging Face may count against our download limit."
    return lk.get("text", "")


def repeat_words(edges: list) -> list[dict]:
    """Repeat rows between steps; over SHOWN repeats in all fold into one count with the names in details."""
    how = {"fetch": "downloaded", "pair": "measured", "failure": "failed"}
    reps = [(e, r) for e in edges for r in e.get("repeats") or []]
    if len(reps) > SHOWN:
        return [{"text": f"{len(reps)} models were handled more than once between steps.", "kind": "many", "jobs": (),
                 "details": [f"{e['src']} to {e['dst']}: {r['name']} {how.get(r.get('kind'), 'handled')} {r['n']} times" for e, r in reps]}]
    return [{"text": f"Between {_STAGE.get(e['src'], e['src'])} and {_STAGE.get(e['dst'], e['dst'])}, {r['name']} was "
                     f"{how.get(r.get('kind'), 'handled')} {r['n']} times.", "kind": str(r.get("kind")), "details": [], "jobs": r.get("jobs") or ()}
            for e, r in reps]


def yield_words(y: dict) -> dict:
    """One plain sentence per lane for the longest window; the table stays in details."""
    wins = (y or {}).get("windows") or {}
    if not wins or y.get("error"):
        return {"lines": [], "days": ""}
    key = max(wins, key=lambda d: int(d))
    lines = []
    for x in wins[key]["lanes"]:
        per, share = x["hours_per_decided"], x["undecided_share"]
        got = f"{per:.1f} GPU hours per finished verdict" if per is not None else "no finished verdict"
        adopt = f"{x['adopted']} adopted of {x['plausible']} plausible" if x["plausible"] else "nothing plausible to adopt"
        waste = f"; {share:.0%} of measuring time ended without a verdict" if share is not None else ""
        lines.append({"lane": x["lane"], "red": bool(x["red"]),
                      "text": f"{_lane(x['lane'] or '(none)')}, last {key} days: {got}, {adopt}{waste}; "
                              f"{x['wasted_gib']:.1f} of {x['gib']:.1f} GiB downloaded was wasted."})
    return {"lines": lines, "days": key}


def features_words(fe: dict) -> str:
    rows = (fe or {}).get("rows") or []
    if not rows or fe.get("error"):
        return ""
    loud = [r for r in rows if r["state"] in ("broken", "paused", "parked", "unknown")]
    if not loud:
        return f"All {len(rows)} features are working or on demand."
    c = {}
    for r in loud:
        c[r["state"]] = c.get(r["state"], 0) + 1
    return f"{len(loud)} of {len(rows)} features need a look ({', '.join(f'{n} {k}' for k, n in c.items())}). Open a group below to see which."


def _deploy_tile(d: dict, now: float) -> list[str]:
    if d.get("error"):
        return ["Deploy state could not be read."]
    out = ["A deploy is in progress." if d.get("in_progress") else
           f"The last {d['failing']} deploys failed." if d.get("failing") else
           f"The machine serves code that is {_plural(d['behind'], 'commit')} behind main." if d.get("behind") else
           "The machine serves the newest code." if d.get("head") and d.get("main") else "Whether the machine serves the newest code is unknown."]
    last = d.get("last") or {}
    out.append(f"The last deploy was {_ago(last.get('at'), now)}." if last.get("at") else "No deploy in the last 7 days.")
    if (d.get("wait") or {}).get("since"):
        out.append(f"A release has waited {_ago(d['wait']['since'], now).removesuffix(' ago')} to deploy.")
    elif d.get("blocked"):
        out.append("The next deploy is blocked; the reason is in details.")
    else:
        out.append("The next deploy starts at the next check.")
    return out


def _monitor_tile(mon: dict, now: float) -> list[str]:
    if mon.get("error"):
        return ["The monitor could not be read."]
    checks = mon.get("checks") or []
    bad = [c["check"].replace("_", " ") for c in checks if not c["ok"]]
    out = ["Monit, the watchdog, is running." if mon.get("running") else "Monit, the watchdog, is not running, so nothing is watching the machine."]
    if bad:
        out.append(f"{len(bad)} of {len(checks)} checks are failing: {_names(bad)}.")
    elif checks:
        out.append(f"All {len(checks)} checks pass.")
    if not mon.get("current"):
        out.append("Its configuration is out of date.")
    out.append("Alerts reach the webhook." if mon.get("alerting") else "Alerts show on the desktop only.")
    out.append(f"The last alert was {_ago(mon['last_alert_at'], now)}." if mon.get("last_alert_at") else "No alert fired lately.")
    return out


def _services_tile(sv: dict, now: float) -> list[str]:
    if sv.get("error"):
        return ["Services could not be read."]
    lane, nodes = sv.get("lane") or {}, sv.get("nodes") or []
    out = []
    if lane:
        gen = lane.get("generating")
        out.append(f"The {lane.get('lane')} lane is answering requests." if gen else
                   f"The {lane.get('lane')} lane cannot answer requests." if gen is False else
                   f"Whether the {lane.get('lane')} lane answers has not been checked.")
    down = [n["node"] for n in nodes if n.get("down_now")]
    out.append(f"{len(down)} of {len(nodes)} machines are down: {_names(down)}." if down else
               f"All {len(nodes)} machines are up." if nodes else "No other machines are listed.")
    out += [f"{n['node']} was out {n['down_s'] / 60:.0f} min in the last 24 h." for n in nodes if n.get("down_s") and not n.get("down_now")][:SHOWN]
    return out


def _store_tile(s: dict, now: float) -> list[str]:
    out = ["The store, the database behind this page, is up." if s.get("up") else "The store is down, so jobs and history cannot be read."]
    b = s.get("backup_at")
    out.append(f"The last backup was {_ago(b, now)}." if b else "No backup has been taken yet.")
    return out


def _discovery_tile(disc: dict, now: float) -> list[str]:
    if disc.get("error"):
        return ["Discovery could not be read."]
    out = [_running(disc) if disc.get("status") == "running" else
           f"Discovery last ran {_ago(disc.get('finished'), now)}." if disc.get("finished") else "Discovery has not reported."]
    if disc.get("next"):
        out.append(f"It runs again around {_day(disc['next'])}." + (" It is overdue." if disc.get("overdue") else ""))
    sp = disc.get("spend") or {}
    if not sp.get("error") and sp.get("waiting") is not None:
        out.append(f"{_plural(sp['waiting'], 'model waits', 'models wait')} for a screen or measurement"
                   + (f"; the last one ran {_ago(sp['last_run_at'], now)}." if sp.get("last_run_at") else "."))
    return out


def tile_words(r: dict, now: float) -> dict:
    """Each tile's plain body lines; the raw lines are kept beside them for the details expander."""
    from harness import status_page
    fns = {"Deploy": ("deploy", _deploy_tile), "Monitor": ("monitor", _monitor_tile), "Services": ("services", _services_tile),
           "Store": ("store", _store_tile), "Discovery": ("discovery", _discovery_tile)}
    raw = status_page.lines(r)
    out = {}
    for name, (key, fn) in fns.items():
        out[name] = {"lines": fn(r.get(key) or {}, now), "details": raw.get(name) or []}
    for name in ("Queue", "Ratio"):
        out[name] = {"lines": raw.get(name) or [], "details": []}
    return out


def panels(r: dict, now: float) -> dict:
    """Every lower panel's plain words, kept in the JSON beside the page that draws them."""
    fl = r.get("discovery_flow") or {}
    return {"tiles": tile_words(r, now), "wip": wip_words(fl.get("wip") or []), "flow": flow_words(fl),
            "yield": yield_words(r.get("pipeline_yield") or {}), "features": features_words(r.get("features") or {})}
