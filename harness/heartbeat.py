"""What the discovery loop is doing while it runs, and whether it is still alive. #251."""
from __future__ import annotations

import contextlib
import json
import os
import plistlib
import re
import time
from pathlib import Path

from harness import atomic_file
from harness import stale_temp

RUNNING = "running"
FINISHED = "finished"
#: No progress for this long reads as stalled when the step declared no deadline of its own. #705.
STALL_S = 3 * 3600
#: How late a sweep may start past the installed discover schedule's longest gap. #625, #705.
SWEEP_SLACK_S = 3600

clock = time.time


def path() -> Path:
    from harness import paths
    return paths.home() / "loop-heartbeat.json"


def ago(seconds: float) -> str:
    """Return a short human-readable duration for a number of seconds."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        hours = seconds // 3600
        minutes = seconds % 3600 // 60
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    days = seconds // 86400
    hours = seconds % 86400 // 3600
    return f"{days}d {hours}h" if hours else f"{days}d"


def alive(pid: int) -> bool:
    """Does a process with this pid exist here; unknown counts as alive."""
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _write(data: dict) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = stale_temp.temp(p, "{name}.{pid}.{thread}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    atomic_file.replace(tmp, p)


def read() -> dict | None:
    try:
        got = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


#: When the heartbeat's writer started, as proc_identity.started reads it; a file without it is judged by pid alone. #1774.
PID_STARTED = "pid_started"


def _me() -> dict:
    from harness import proc_identity
    return {"pid": os.getpid(), PID_STARTED: proc_identity.started(os.getpid())}


def _mine() -> dict | None:
    got = read()
    if not got or got.get("pid") != os.getpid():
        return None
    return got if not got.get(PID_STARTED) or got[PID_STARTED] == _me()[PID_STARTED] else None


def live(data: dict | None, check=None) -> bool:
    """Whether the process a heartbeat names runs and is the one that wrote it, not one given its pid since. #1774."""
    from harness import proc_identity
    data = data or {}
    pid = int(data.get("pid") or 0)
    if not (check or alive)(pid):
        return False
    return not data.get(PID_STARTED) or proc_identity.same({"pid": pid, "started": data[PID_STARTED]}) is not False


#: When a loop last handed stale too-big refusals back to inspect; kept across loops. #904.
REOPENED_TOO_BIG = "reopened_too_big"
#: When a loop last re-read every attachment's card under #949's rule; kept across loops.
REDERIVED_ATTACHMENTS = "rederived_attachments_949"
#: When a loop last requeued the refusals sized by the listing's sum, on code that sizes by variant. #947, #972.
REQUEUED_OLD_SIZING = "requeued_old_sizing_947"
#: When a loop last requeued the weights a parent's ranking retired. #954, #972.
REOPENED_UNRANKED = "reopened_unranked_954"
#: When a loop last rewrote every screen runtime decline's until by its cause. #950, #972.
REWROTE_RUNNER_GAPS = "rewrote_runner_gaps_950"
#: When a loop last requeued the refusals whose until this machine meets. #1055.
REOPENED_REVISITABLE = "reopened_revisitable_1055"
#: When a loop last moved past-screen reopens from inspect to the measure queue. #1060.
MOVED_PAST_SCREEN = "moved_past_screen_1060"
#: The {lane: cases} that last requeue judged cases: untils by. #1361.
REVISIT_CASES = "revisit_cases_1361"
#: The verdict ids that last requeue found met, for every until kind. #1749.
REVISIT_MET = "revisit_met_1749"
KEPT = (REOPENED_TOO_BIG, REDERIVED_ATTACHMENTS, REQUEUED_OLD_SIZING, REOPENED_UNRANKED, REWROTE_RUNNER_GAPS,
        REOPENED_REVISITABLE, MOVED_PAST_SCREEN, REVISIT_CASES, REVISIT_MET)


def code_commit(repo: Path | None = None) -> str:
    """The commit the checkout this code was imported from has checked out, read from .git; '' when unreadable. #1000."""
    from harness import paths
    from harness import repo as checkout
    repo = paths.REPO if repo is None else Path(repo)
    try:
        gitdir, common = checkout.git_dirs(repo)
        head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head
        ref = head[4:].strip()
        for d in (gitdir, common):
            if (d / ref).is_file():
                return (d / ref).read_text(encoding="utf-8").strip()
        packed = (common / "packed-refs").read_text(encoding="utf-8").splitlines()
    except (OSError, IndexError, UnicodeDecodeError):
        return ""
    return next((line.split()[0] for line in packed if line.endswith(f" {ref}")), "")


def code_moved(data: dict | None, head: str = "", alive=alive) -> str:
    """How the commit a loop started on differs from the one it finished on, or from `head` while it runs; '' when not. #1000."""
    start = (data or {}).get("commit") or ""
    if not start:
        return ""
    if data.get("state") == FINISHED:
        end, how = data.get("finished_commit") or "", "finished on"
    elif live(data, alive):
        end, how = head, "is still running under"
    else:
        return ""
    if not end or end == start:
        return ""
    return (f"the sweep started on {start[:8]} and {how} {end[:8]}: a deploy landed under it, "
            f"so it ran {start[:8]}'s code")


def start(lane: str = "", total: int = 0, cycle: str = "") -> dict:
    now = clock()
    kept = {k: v for k, v in (read() or {}).items() if k in KEPT}
    data = {**kept, "state": RUNNING, **_me(), "lane": lane, "tier": "",
            "candidate": "", "step": 0, "total": int(total), "item": 0, "items": 0,
            "started": now, "updated": now, "finished": None, "rc": None, "error": "",
            "commit": code_commit()}
    if cycle:
        data[CYCLE] = cycle
    _write(data)
    return data


#: The queued sweep a heartbeat follows across its step jobs, and the job its next step waits in. #1508.
CYCLE = "cycle"
NEXT_JOB = "next_job"


def attach(cycle: str) -> dict | None:
    """Make this step process the running sweep `cycle`'s writer; None when the heartbeat follows another. #1508."""
    data = read()
    if not cycle or not data or data.get(CYCLE) != cycle or data.get("state") != RUNNING:
        return None
    data.update(_me(), updated=clock(), waiting="")
    data.pop(NEXT_JOB, None)
    _write(data)
    return data


def handoff(job: str, tier: str) -> None:
    """Record that this sweep's next step, `tier`, waits in the queue as `job`; a no-op unless this process writes it."""
    data = _mine()
    if data is None or data.get("state") != RUNNING:
        return
    data.update({NEXT_JOB: job, "waiting": f"the {tier} step waits in the queue as job {job}", "updated": clock()})
    _write(data)


def _queued(job: str) -> bool:
    from harness import workqueue as wq
    try:
        got = wq.get(job)
    except Exception:  # noqa: BLE001 - an unreadable queue cannot vouch for the sweep
        return False
    return bool(got) and got.get("state") in (wq.PENDING, wq.RUNNING)


def beat(tier: str, step: int, total: int | None = None, candidate: str = "",
         item: int = 0, items: int = 0) -> None:
    """Record progress; a no-op unless this process started the heartbeat."""
    data = _mine()
    if data is None or data.get("state") != RUNNING:
        return
    data.update(tier=tier, step=int(step), candidate=candidate, item=int(item),
                items=int(items), updated=clock(), deadline_s=None, waiting="", landed=0)
    if total is not None:
        data["total"] = int(total)
    _write(data)


def landed(nbytes: int, candidate: str = "") -> None:
    """Record that a download has written `nbytes` since it began; a no-op unless this process started the heartbeat. #771."""
    data = _mine()
    if data is None or data.get("state") != RUNNING:
        return
    data.update(landed=int(nbytes), updated=clock())
    if candidate:
        data["candidate"] = candidate
    _write(data)


def expect(deadline_s: float | None, waiting: str = "") -> None:
    """Record the current step's deadline, or what it is waiting behind; a no-op unless this process started it."""
    data = _mine()
    if data is None or data.get("state") != RUNNING:
        return
    data.update(deadline_s=float(deadline_s) if deadline_s else None, waiting=waiting, updated=clock())
    _write(data)


def waiting(message: str) -> None:
    """Record that this loop waits behind the machine lock, for as long as its holder declared."""
    from harness import exclusive
    expect(exclusive.holder().get("deadline_s"), waiting=message)


@contextlib.contextmanager
def held(kind: str, deadline_s: float | None = None, say=None):
    """Take the machine lock declaring `deadline_s`; while waiting, the loop reads the holder's deadline. #705."""
    from harness import exclusive

    def announce(message):
        if say:
            say(message)
        waiting(message)

    with exclusive.held(kind, announce=announce, deadline_s=deadline_s) as waited:
        expect(deadline_s)
        yield waited


def mark(key: str, at: float | None = None) -> None:
    """Record when this loop did `key`; a no-op unless this process started the heartbeat."""
    data = _mine()
    if data is None or data.get("state") != RUNNING:
        return
    data[key] = clock() if at is None else float(at)
    _write(data)


#: The sweep ceiling a finished loop left unused and why, or None. #1082.
CEILING_UNUSED = "ceiling_unused"
#: The measure step's diversity picks and what it said about its reserved slots. #1111.
DIVERSITY = "diversity"


def note(key: str, value) -> None:
    """Record a JSON value under `key` on this loop's heartbeat; a no-op unless this process started it."""
    data = _mine()
    if data is None or data.get("state") != RUNNING:
        return
    data[key] = value
    _write(data)


def marked(key: str, data=None) -> float | None:
    """When a loop last did `key`, or None. #972."""
    data = read() if data is None else data
    got = (data or {}).get(key)
    return float(got) if got else None


def reopened_too_big(data=None) -> float | None:
    """When a loop last requeued the stale too-big refusals, or None. #904."""
    return marked(REOPENED_TOO_BIG, data)


def progress_at(data: dict, holder: dict | None = None) -> float:
    """When the loop last moved: its own update, or while it waits on the lock, the holder's later beat. #775."""
    at = float(data.get("updated") or data.get("started") or 0)
    if not data.get("waiting"):
        return at
    if holder is None:
        from harness import exclusive
        holder = exclusive.holder()
    return max(at, float((holder or {}).get("beat") or 0))


def stall_after(data: dict) -> float:
    """Seconds without a beat before this loop reads as stalled: the step's own deadline when it set one."""
    own = float(data.get("deadline_s") or 0)
    return own if own > STALL_S else STALL_S


#: Why and before which step a loop paused itself, or absent. #1481.
PAUSED = "paused"
#: Set by a loop that yields at its next checkpoint on SIGUSR1, so a due deploy asks it rather than waits. #1675.
YIELDS = "yields_to_deploy"


def pause(tier: str, reason: str) -> None:
    """Record that this loop paused itself before `tier`, and why; a no-op unless this process started it."""
    note(PAUSED, {"at": clock(), "tier": tier, "reason": reason})


def finish(rc: int | None = None, error: str = "") -> None:
    data = _mine()
    if data is None:
        return
    now = clock()
    data.update(state=FINISHED, rc=rc, error=error, finished=now, updated=now, finished_commit=code_commit())
    _write(data)


def status(data: dict | None, alive=alive, queued=None) -> str:
    if not data:
        return ""
    if data.get("state") == FINISHED:
        return "finished"
    if data.get(NEXT_JOB) and (queued or _queued)(data[NEXT_JOB]):
        # Between step jobs no process runs; the sweep lives while its next step waits in the queue. #1508.
        return "running"
    if not live(data, alive):
        return "stalled"
    if clock() - progress_at(data) > stall_after(data):
        return "stalled"
    return "running"


def _size(n) -> str:
    n = float(n)
    return f"{n / 1024 ** 3:.1f} GiB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MiB"


def _where(d: dict) -> str:
    out = f"{d.get('tier') or 'starting'}, step {d.get('step', 0)} of {d.get('total', 0)}"
    if d.get("candidate"):
        out += f", {d['candidate']}"
        if d.get("items"):
            out += f" ({d.get('item', 0)} of {d['items']})"
    if d.get("landed"):
        out += f", {_size(d['landed'])} landed"
    if d.get("waiting"):
        out += f", {d['waiting']}"
    return out


def summary(alive=alive, queued=None) -> dict | None:
    """The heartbeat, its status and age, and one line saying so; None when no loop has run."""
    d = read()
    if d is None:
        return None
    st = status(d, alive=alive, queued=queued)
    now = clock()
    age = now - (progress_at(d) if d.get("updated") else now)
    lane = f" ({d['lane']} lane)" if d.get("lane") else ""
    if st == "finished" and d.get(PAUSED):
        p = d[PAUSED]
        line = f"last discovery loop{lane} paused {ago(age)} ago before {p.get('tier')}: {p.get('reason')}"
    elif st == "finished":
        rc = d.get("rc")
        how = f"rc {rc}" if rc is not None else f"error: {d.get('error', '')}"
        line = f"last discovery loop{lane} finished {ago(age)} ago, {how}"
    elif st == "stalled":
        gone = "" if live(d, alive) else f", process {d.get('pid')} is gone"
        line = (f"discovery loop stalled{lane}: no progress for {ago(age)}{gone}; "
                f"last at {_where(d)}")
    else:
        line = (f"discovery loop running{lane}: {_where(d)}; started "
                f"{ago(now - float(d.get('started') or now))} ago, last progress "
                f"{ago(age)} ago")
    return {**d, "status": st, "age_s": age, "line": line}


def sweep_every_s(hours) -> int:
    """The longest gap in seconds between consecutive daily firings at these local hours."""
    got = sorted({int(h) % 24 for h in hours})
    if not got:
        return 24 * 3600
    gaps = [b - a for a, b in zip(got, got[1:])] + [got[0] + 24 - got[-1]]
    return max(gaps) * 3600


def discover_unit() -> Path:
    """Where scripts/launchd.sh installs the discover agent."""
    from harness import volume
    return volume.agent_unit(f"{volume.prefix()}.discover")


def _hours(text: str) -> list[int]:
    return sorted(int(h) for h in text.split())


def _installed_hours() -> list[int]:
    try:
        cal = plistlib.loads(discover_unit().read_bytes()).get("StartCalendarInterval")
        cal = [cal] if isinstance(cal, dict) else list(cal or [])
        return sorted(int(c["Hour"]) for c in cal if isinstance(c, dict) and "Hour" in c)
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def _default_hours() -> list[int]:
    script = Path(__file__).resolve().parents[1] / "scripts" / "launchd.sh"
    try:
        m = re.search(r'^DISCOVER_HOURS="\$\{DISCOVER_HOURS:-([^}]+)\}"',
                      script.read_text(encoding="utf-8"), re.M)
        return _hours(m.group(1)) if m else []
    except (OSError, ValueError):
        return []


def _env_hours() -> list[int]:
    try:
        return _hours(os.environ.get("DISCOVER_HOURS", ""))
    except ValueError:
        return []


def discover_hours() -> list[int]:
    """The installed discover agent's hours, else DISCOVER_HOURS, else scripts/launchd.sh's default."""
    return _installed_hours() or _env_hours() or _default_hours() or [21]


def overdue(data=None) -> str:
    """'' when the last discovery loop started within the schedule's longest gap plus SWEEP_SLACK_S; otherwise why."""
    if data is None:
        data = read()
    if data is None or "started" not in data:
        return "no discovery loop has run on this machine"
    every = sweep_every_s(discover_hours())
    age = clock() - float(data["started"])
    late = age > every + SWEEP_SLACK_S
    return f"last discovery loop started {ago(age)} ago; the schedule starts one every {ago(every)}" if late else ""
