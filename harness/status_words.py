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
