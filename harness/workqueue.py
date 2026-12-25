"""Jobs from any caller, by priority then id within each resource class (resources.py): one GPU job at a time, the rest up to their capacity, while memory pressure is normal; GPU jobs and deploys behind the contention gate. #353, #573, #1153, #1509.

Jobs are rows in the store's `jobs` table (#418). The runner flock and the
paused flag stay files: a kernel lock and an operator switch.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from harness import (exclusive, job_claim, job_procs, job_settle, job_state as js, paths, queue_hold, queue_pause,
                     resources, store_home)
from harness.job_release import stale_schema

from harness.job_procs import alive, item_ended, item_s, job_venv, spawn_group, stop_group  # noqa: F401 - #1902
from harness.job_settle import confirms, resume_argv  # noqa: F401 - #1902
from harness.queue_pause import (hold_for_deploy, pause, paused, paused_for_deploy, preempt_for_deploy,  # noqa: F401
                                 release_for_deploy, resume, settle_deploys, watch_deploys)

PENDING, RUNNING, DONE, FAILED = js.PENDING, js.RUNNING, js.DONE, js.FAILED
CANCELLED, PAUSED = js.CANCELLED, js.PAUSED
#: The resource classes the worker starts by; a deploy runs alone. #1153, #1506, #1508.
GPU, CLOUD, DEPLOY = resources.GPU, resources.NETWORK, resources.DEPLOY
#: How often a worker with jobs running looks for one it can start beside them. #1153.
WATCH_S = 5.0
#: How long a cancelled job's process group gets to exit before it is killed. #628.
CANCEL_GRACE_S = 30.0

#: Set in a job's environment so evals.run can stamp the run it stores. #418.
JOB_ENV = "LH_JOB_ID"
#: Seconds of cases one queue item of an eval runs before the eval goes back to pending to wait its turn. #1618.
ITEM_S = 600.0
#: Hours of waiting that raise a pending job's priority by one, so a low-priority job is never starved. #2438.
AGING_H = 2.0
#: Set for a job the worker runs in items: an eval stops at the item's end and marks it, the next item resumes it.
ITEM_ENV = "LH_QUEUE_ITEM_S"

_STAMP = "%Y-%m-%dT%H:%M:%S"


def root() -> Path:
    """The queue's directory: runner.lock, the paused flag, and pre-#418 job files."""
    d = paths.home() / "queue"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_dir() -> Path:
    d = paths.logs() / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d


@contextmanager
def _store(conn=None):
    if conn is not None:
        yield conn
        return
    from harness import memory_store as ms
    opened = ms.connect()
    try:
        yield opened
    finally:
        opened.close()


def _iso(t) -> str:
    return time.strftime(_STAMP, time.localtime(t)) if t else ""


def _epoch(stamp) -> float | None:
    try:
        return time.mktime(time.strptime(str(stamp), _STAMP))
    except (TypeError, ValueError, OverflowError):
        return None


def label(job_id) -> str:
    return f"{int(job_id):04d}"


def _key(job_id) -> int | None:
    s = str(job_id).strip()
    return int(s) if s.isdigit() else None


def _machine(conn) -> int | None:
    from harness import memory_store as ms
    return ms.remember_machine(conn)


def _row(conn, r) -> dict:
    runs = [x["id"] for x in conn.execute(
        "SELECT id FROM runs WHERE job_id = ? ORDER BY id", (r["id"],))]
    return {"id": label(r["id"]), "title": r["title"], "kind": r["kind"],
            "output": r["output"], "priority": int(r["priority"]),
            "argv": json.loads(r["argv"] or "[]"), "cwd": r["cwd"],
            "state": r["state"], "added": _iso(r["created_at"]),
            "started": _iso(r["started_at"]), "finished": _iso(r["finished_at"]),
            "rc": r["rc"], "log": r["log"], "note": r["note"], "reason": r["reason"],
            "requested_by": r["requested_by"], "machine_id": r["machine_id"],
            "not_before": _iso(r["not_before"]), "runs": runs,
            "resource": r["resource"]}


def _select(conn, where: str = "", args=()) -> list[dict]:
    rows = conn.execute(f"SELECT * FROM jobs {where} ORDER BY id", args).fetchall()
    return [_row(conn, r) for r in rows]


def last_of_kind(conn, kind: str, n: int) -> list[dict]:
    """The newest `n` jobs of `kind`, oldest first; the table's other rows are not read. #2188."""
    rows = conn.execute("SELECT * FROM jobs WHERE kind = ? ORDER BY id DESC LIMIT ?", (kind, n)).fetchall()
    return [_row(conn, r) for r in reversed(rows)]


def jobs(conn=None) -> list[dict]:
    with _store(conn) as c:
        return _select(c)


def _git(path: Path, *args: str) -> str | None:
    from harness import cuts
    try:
        with cuts.timeout("harness/workqueue.py:_git->subprocess.run(timeout)", f"git {' '.join(args)}"):
            out = subprocess.run(["git", "-C", str(path), *args], capture_output=True,
                                 text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def deployed() -> Path | None:
    """The deploy checkout, when this machine has one."""
    deploy = paths.deploy_checkout()
    return deploy if deploy is not None and (deploy / ".git").exists() else None


def queue_cwd(caller, deploy, explicit: str = "") -> str:
    """Where a queued job runs: the deploy, unless the caller's checkout is at another commit. #645."""
    if explicit:
        return str(Path(explicit).resolve())
    caller = Path(caller).resolve()
    if deploy is None:
        return str(caller)
    deploy = Path(deploy).resolve()
    top = _git(caller, "rev-parse", "--show-toplevel")
    if top is None:
        return str(deploy)
    if Path(top).resolve() == deploy:
        return str(caller)
    mine, theirs = _git(caller, "rev-parse", "HEAD"), _git(deploy, "rev-parse", "HEAD")
    if mine and mine == theirs:
        return str(deploy)
    raise ValueError(
        f"this checkout ({top}) is at {(mine or 'no commit')[:8]} but the deploy "
        f"({deploy}) is at {(theirs or 'no commit')[:8]}, and a queued job would run "
        f"this checkout's code; pass --cwd {caller} to mean it, or queue from the deploy")


def at_clock(hhmm: str, now: float) -> float:
    """The next local HH:MM at or after now. #900."""
    from datetime import datetime, timedelta
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", hhmm.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError(f"a start time is HH:MM, not {hhmm!r}")
    t = datetime.fromtimestamp(now)
    at = t.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    return (at if at >= t else at + timedelta(days=1)).timestamp()


def at_date(spec: str, now: float) -> float:
    """A local 'YYYY-MM-DD HH:MM' as that exact time; one already past is refused. #1297."""
    from datetime import datetime
    text = spec.strip().replace("T", " ")
    at = None
    for form in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            at = datetime.strptime(text, form)
            break
        except ValueError:
            continue
    if at is None:
        raise ValueError(f"a start time is HH:MM or YYYY-MM-DD HH:MM[:SS], not {spec!r}")
    if at.timestamp() < now:
        raise ValueError(f"the start {spec!r} is in the past")
    return at.timestamp()


#: The start a caller from before #1509 may still name; the contention gate, not the clock, now holds GPU work.
NIGHT = "night"


def start_at(spec: str, now: float | None = None) -> float | None:
    """'' or 'night' -> None, 'HH:MM' -> its next occurrence, 'YYYY-MM-DD HH:MM' -> then. #900, #1297, #1509."""
    spec = (spec or "").strip()
    if not spec or spec == NIGHT:
        return None
    now = time.time() if now is None else now
    return at_date(spec, now) if re.match(r"\d{4}-", spec) else at_clock(spec, now)


def _schema_file(cwd) -> Path | None:
    here = Path(cwd).resolve()
    return next((f for f in (t / "harness" / "memory_store" / "schema.py" for t in (here, *here.parents))
                 if f.is_file()), None)


def code_schema(cwd) -> int | None:
    """The SCHEMA_VERSION the nearest checkout at or above cwd speaks, read as text; None outside one. #1348."""
    schema = _schema_file(cwd)
    m = schema and re.search(r"^SCHEMA_VERSION\s*=\s*(\d+)", schema.read_text(encoding="utf-8"), re.M)
    return int(m.group(1)) if m else None


#: Planners that rerun a model the lane already measured (a knob sweep, a reverify), so no repo screen comes first. #1353
REMEASURES = ("sweep", "reverify")


def add(argv: list[str], title: str = "", cwd: str = "", kind: str = "command",
        output: str = "", priority: int = 0, requested_by: str = "",
        not_before: float | None = None, conn=None, resource: str = "", commit: bool = True) -> dict:
    if not commit and conn is None:
        raise ValueError("an uncommitted job needs the caller's connection")
    if resource:
        resources.check(resource)
    if not argv:
        raise ValueError("a job needs a command")
    if resources.node_of(resource) and resources.classify(argv, kind) != resource:
        raise ValueError(f"not queued: {resource} runs only an eval whose every candidate that node serves first")
    first = str(argv[0])
    if first.startswith("-"):
        raise ValueError(f"the command starts with {first!r}: an option this "
                         f"soh did not recognise was taken as the command")
    if any(c.isspace() for c in first) and not os.path.exists(first):
        raise ValueError(f"{first!r} is a whole command line in one argument; "
                         f"split it into words (zsh does not word-split $VAR). #363")
    if "evals.run" in [str(a) for a in argv]:
        from evals import run
        spend = run.argv_spend_refusal(argv) or (
            "" if requested_by in REMEASURES else run.argv_screen_refusal(argv))
        if spend:
            raise ValueError(f"not queued: {spend}")
    if "adopt" in [str(a) for a in argv]:
        from harness.commands import adopt as adopt_cmd
        unscreened = adopt_cmd.argv_screen_refusal(argv)
        if unscreened:
            raise ValueError(f"not queued: {unscreened}")
    with _store(conn) as c:
        stale = stale_schema(cwd or os.getcwd(), c)
        if stale:
            raise ValueError(f"not queued: {stale}")
        machine = _machine(c)
        # The store assigns the id inside the insert, so two writers cannot collide. #418.
        cur = c.execute(
            "INSERT INTO jobs (title, kind, output, priority, argv, cwd, state, reason, "
            "created_at, requested_by, machine_id, not_before, resource) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (title or " ".join(argv), kind, output, int(priority),
             json.dumps([str(a) for a in argv]), cwd or os.getcwd(), PENDING, js.ADDED,
             time.time(), requested_by, machine,
             None if not_before is None else float(not_before), resource))
        if commit:
            c.commit()
        return _select(c, "WHERE id = ?", (cur.lastrowid,))[0]


def _is_reverify(job: dict) -> bool:
    from harness import reverify
    return (job.get("requested_by") or "") == reverify.REQUESTED_BY


def _ran(job: dict) -> bool:
    return job.get("rc") is not None or bool(job.get("finished")) or bool(job.get("runs"))


def since(job: dict) -> float:
    """When a pending job began to wait: its request, or a dated first start if later; a job that already ran keeps its request, a reverify that ran a slice waits from its last stop. #2438, #2447, #2630."""
    added = _epoch(job.get("added")) or 0.0
    if _is_reverify(job) and _ran(job):
        return max(added, _epoch(job.get("finished")) or 0.0)
    if job.get("rc") is not None:
        return added
    return max(added, _epoch(job.get("not_before")) or 0.0)


def age_s(job: dict, now: float | None = None) -> float:
    return max((time.time() if now is None else now) - since(job), 0.0)


def effective(job: dict, now: float | None = None) -> float:
    """A job's priority plus its hours waited over AGING_H. #2438."""
    return int(job.get("priority") or 0) + age_s(job, now) / 3600.0 / AGING_H


def overdue(job: dict, now: float | None = None) -> bool:
    """A reverify job that never ran and has waited DUE_SHARE of reverify_pending_expiry: it runs once ahead of aged batch work, so waiting on the queue alone never expires it; one that ran a slice keeps its own priority. #2457, #2630."""
    from harness import reverify
    return _is_reverify(job) and not _ran(job) and age_s(job, now) >= reverify.DUE_SHARE * reverify.PENDING_EXPIRY_S


def order(got: list[dict], now: float | None = None) -> list[dict]:
    """Run order: a deploy, then a job a client waits on, then an overdue reverify, then highest effective priority, ties to the longest waiting, then the order added. #361, #2438, #2449, #2457."""
    from harness import contention
    now = time.time() if now is None else now
    return sorted(got, key=lambda j: (j["kind"] != DEPLOY, contention.batch(j), not overdue(j, now), -effective(j, now), since(j), int(j["id"])))


def _here(c) -> tuple[str, tuple]:
    """Jobs this machine's worker may take: a shared store holds other machines' too."""
    from harness import machine_scope
    return machine_scope.here(c, "jobs.claimable")


def pending(conn=None, now: float | None = None) -> list[dict]:
    with _store(conn) as c:
        where, args = _here(c)
        return order(_select(c, f"WHERE state = ? AND {where}", (PENDING, *args)), now)


def due(job: dict, now: float | None = None) -> bool:
    """Whether a job's earliest start has come. #900."""
    at = _epoch(job.get("not_before")) if job.get("not_before") else None
    return at is None or at <= (time.time() if now is None else now)


def ready(conn=None, now: float | None = None) -> list[dict]:
    """Pending jobs whose start time has come, in run order; a deploy only with no sweep running, and no measurement while it waits. #900, #1506, #1672."""
    from harness import hold
    with _store(conn) as c:
        got = [j for j in pending(c, now) if due(j, now)]
    if any(j["kind"] == DEPLOY for j in got):
        from harness import deploy
        if deploy.paused():
            got = [j for j in got if j["kind"] != DEPLOY]
        elif deploy.blocked() or queue_pause.loop_wait(now):
            got = [j for j in got if j["kind"] != DEPLOY and not hold.measurement(j)]
    return hold.startable(got, conn, now)


def _claimed(c) -> tuple[str, tuple]:
    """Jobs this machine claimed: an unowned running job is nobody's to recover. #703."""
    from harness import machine_scope
    return machine_scope.here(c, "jobs.claimed")


def running_here(conn=None) -> list[dict]:
    """Every job this machine's worker is running, oldest first. #1153."""
    with _store(conn) as c:
        where, args = _claimed(c)
        return _select(c, f"WHERE state = ? AND {where}", (RUNNING, *args))


def current(conn=None) -> dict | None:
    """The job this machine's worker is running, the GPU one when cloud evals run beside it, or None. #588, #1153."""
    got = running_here(conn)
    gpu = [j for j in got if needs(j) == GPU]
    return (gpu or got or [None])[-1]


def running_between(t0: float, t1: float, conn=None) -> list[dict]:
    """Jobs this machine ran at any moment of [t0, t1], oldest first: a run started by t1 and not finished before t0, of any run of the job. #2392, #2452."""
    with _store(conn) as c:
        where, args = _claimed(c)
        return _select(c, "WHERE ((started_at IS NOT NULL AND started_at <= ? AND "
                          "(finished_at >= ? OR (finished_at IS NULL AND state = ?))) OR id IN "
                          "(SELECT job_id FROM job_runs WHERE started_at <= ? AND (finished_at >= ? OR "
                          f"(finished_at IS NULL AND EXISTS (SELECT 1 FROM jobs j WHERE j.id = job_runs.job_id AND j.state = ?))))) AND {where}",
                       (t1, t0, RUNNING, t1, t0, RUNNING, *args))


def durations(title: str, conn=None, anywhere: bool = False) -> list[float]:
    """Seconds each finished, successful job with this title took here, or on any machine. #588, #697."""
    with _store(conn) as c:
        here, args = ("1 = 1", ()) if anywhere else _claimed(c)
        rows = c.execute("SELECT started_at, finished_at FROM jobs WHERE state = ? "
                         "AND title = ? AND started_at IS NOT NULL "
                         f"AND finished_at IS NOT NULL AND {here}",
                         (DONE, title, *args)).fetchall()
    return [float(r[1]) - float(r[0]) for r in rows if r[1] >= r[0]]


def get(job_id, conn=None) -> dict | None:
    key = _key(job_id)
    if key is None:
        return None
    with _store(conn) as c:
        got = _select(c, "WHERE id = ?", (key,))
    return got[0] if got else None


def _only_pending(c, job_id, sql: str, args=(), verb: str = "changed") -> None:
    """Run `sql` on a pending job; the state test is in the same statement."""
    key = _key(job_id)
    if key is not None and c.execute(sql + " WHERE id = ? AND state = ?",
                                     (*args, key, PENDING)).rowcount == 1:
        c.commit()
        return
    _not_pending(c, job_id, verb)


def _not_pending(c, job_id, verb: str):
    """Raise why a job that is not pending, or not there, cannot be `verb`."""
    c.rollback()
    job = get(job_id, conn=c)
    if job is None:
        raise ValueError(f"no job {job_id}")
    raise ValueError(f"job {job_id} is {job['state']}; only a pending job can be {verb}")


def set_priority(job_id: str, priority: int, conn=None) -> dict:
    with _store(conn) as c:
        _only_pending(c, job_id, "UPDATE jobs SET priority = ?", (int(priority),),
                      "reordered")
        return _select(c, "WHERE id = ?", (_key(job_id),))[0]


def retry(job_id: str, conn=None) -> dict:
    """Queue a failed job's command again as a new job; only a failed job is retried."""
    with _store(conn) as c:
        job = get(job_id, conn=c)
        if job is None:
            raise ValueError(f"no job {job_id}")
        if job["state"] != FAILED:
            raise ValueError(f"job {job_id} is {job['state']}; only a failed job can be retried")
        return add(job["argv"], title=job["title"], cwd=job["cwd"], kind=job["kind"], output=job["output"],
                   priority=job["priority"], requested_by=job["requested_by"], resource=job["resource"], conn=c)


def cancel(job_id: str, conn=None, grace: float = CANCEL_GRACE_S) -> dict:
    """Record a pending job cancelled; stop a running one's process group, wait, and record it cancelled. #628, #1364."""
    with _store(conn) as c:
        job = get(job_id, conn=c)
        if job is None or job["state"] != RUNNING:
            frm = PAUSED if job is not None and job["state"] == PAUSED else PENDING
            note = f"cancelled by soh jobs cancel at {time.strftime(_STAMP)}; " + (
                "it was paused" if frm == PAUSED else "before it started")
            if job is None or not js.move(c, job["id"], frm, CANCELLED, js.CANCEL, note, finished_at=time.time()):
                _not_pending(c, job_id, "cancelled")
            c.commit()
            return get(job_id, conn=c)
    pid = job_claim.await_pid(job["id"], grace)
    if pid is None and job_claim.starting(job["id"]):
        raise ValueError(f"job {job['id']} is still starting after {grace:.0f} s; cancel it again")
    if pid is None:
        raise ValueError(f"job {job['id']} is running but no process of it is on this "
                         f"machine; cancel it where it runs")
    job_procs._cancel_flag(job["id"]).write_text(time.strftime(_STAMP), encoding="utf-8")
    from harness import executors
    how = executors.for_job(job).stop(pid, grace)
    job_settle._settle_cancelled(job, how)
    return get(job["id"]) or job












def itemized(job: dict) -> bool:
    """Whether the worker runs a job in items: a gpu eval or paired adopt that sets no stop of its own. #1618."""
    from evals import run
    argv = [str(a) for a in job.get("argv") or []]
    if ITEM_S <= 0 or needs(job) != GPU or any(a.split("=")[0] in ("--stop-at", "--stop-after") for a in argv):
        return False
    if run.queued_args(argv) is not None:
        return True
    return (resources._verb(argv) == "adopt" and "--challenger" in argv
            and not {"--confirm", "--power", "--from-measurement", "--dry-run"} & set(argv))




































def _pressed(level, now: float) -> tuple[bool, str]:
    """Memory pressure holds every job but a deploy at the head of the queue past its bound on it. #1672."""
    from harness import contention, deploy
    shed = False
    try:
        with _store() as c:
            head = ready(c, now)[:1]
            since = deploy.waiting_since(c, head[0]["id"])[0] if head and head[0]["kind"] == DEPLOY else None
            shed = since is not None and bool(contention.batch_work(c))
    except RuntimeError:
        since = None
    if since is None:
        return False, f"memory pressure level {level}"
    if shed:
        return True, f"memory pressure level {level}; only the deploy starts, and it stops the batch work first"
    if contention.DEPLOY_PRESSURE_S > 0 and now - since < contention.DEPLOY_PRESSURE_S:
        return False, f"memory pressure level {level}; the deploy waits on it until {contention.pressure_until(since)}"
    if contention.DEPLOY_PRESSURE_S <= 0:
        return True, f"memory pressure level {level}; only the deploy starts, which does not wait on it"
    return True, (f"memory pressure level {level}; only the deploy starts, past its "
                  f"{contention.DEPLOY_PRESSURE_S:.0f} s bound on memory pressure")


def _deploy_first(now: float | None) -> bool:
    try:
        with _store() as c:
            head = ready(c, time.time() if now is None else now)[:1]
    except RuntimeError:
        return False
    return bool(head) and head[0]["kind"] == DEPLOY


def _ready_now(now: float | None) -> list[dict]:
    try:
        return ready(now=now)
    except RuntimeError:
        return []


def gate(sample=None, now: float | None = None) -> tuple[bool, str]:
    """(open, why): may the next job start now? A running job always finishes. #573."""
    from harness import agree, disk_clients, env, pressure
    lifted = queue_hold.lift([queue_pause._held_flag(), queue_pause._pause_flag()])
    if queue_pause.paused():
        why = queue_hold.why_paused(queue_pause._pause_flag())
        if queue_hold.disk_of(queue_pause.body() or "") is not None and _deploy_first(now):
            # A deploy takes little space, and the release that frees the disk has to get through. #2066.
            return True, f"{why}; only the deploy starts"
        if disk_clients.waiting(_ready_now(now)):
            # A client's image writes a few MB; the pause is for the multi-GB fetches and measurements. #2494.
            return True, f"{why}; only a client's job starts"
        return False, why
    if lifted:
        ok, why = gate(sample, now)
        return ok, f"{'; '.join(lifted)}; {why}"
    from harness import serve_lease
    serving = serve_lease.held()
    if serving:
        # Serving comes first: a job started now would load a model under a delegation. #1556.
        return False, f"serving {serving}"
    vol = env.unmounted(env.configured())
    if vol:
        return False, f"paused until it returns: the weights volume {vol} {env.NOT_MOUNTED}"
    p = (sample or pressure.sample)()
    short = agree.memory_pressure(p)
    agree.report(short, "queue gate")
    if short.halt:
        return _pressed(p.level, time.time() if now is None else now)
    return True, "memory pressure normal" if p.level is not None else "memory pressure unknown"


def _runner_lock():
    """An fd holding the one-runner lock, or None if a runner already has it."""
    fd = os.open(root() / "runner.lock", os.O_RDWR | os.O_CREAT, 0o644)
    if exclusive._take(fd):
        return fd
    os.close(fd)
    return None


def running() -> bool:
    fd = _runner_lock()
    if fd is None:
        return True
    exclusive._release(fd)
    os.close(fd)
    return False


def _in_group(job: dict):
    """A popen that runs the job under its executor, which leaves its pid where cancel finds it. #628, #1508."""
    from harness import executors
    run = executors.for_job(job).run
    return lambda argv, cwd=None, stdout=None, stderr=None, env=None: run(job, argv, cwd=cwd, stdout=stdout, env=env)


def _claim(job: dict, log: Path) -> bool:
    """Take a pending job for this machine in one statement, so two workers cannot both run it. #703."""
    started = time.strftime(_STAMP)
    from harness import machine_scope
    with _store() as c:
        mid = _machine(c)
        here, args = machine_scope.where("jobs.claimable", mid)
        took = js.move(c, job["id"], PENDING, RUNNING, js.CLAIMED, started_at=_epoch(started), finished_at=None, log=str(log),
                       machine_id=mid, where=here, args=args)
        c.commit()
    if took:
        job.update(state=RUNNING, started=started, log=str(log), machine_id=mid)
    return took


def _unclaim(job: dict, why: str) -> None:
    with _store() as c:
        js.move(c, job["id"], RUNNING, PENDING, js.UNCLAIMED, why, started_at=None, log="")
        c.commit()


def _loads(n) -> str:
    """A lease's detail: which models were resident when it was taken and what it loads. #1617."""
    said = [f"resident {', '.join(n.resident)}" if n.resident else "",
            f"loads {', '.join(f'{s} {g} GiB' for s, g in n.priced)}" if n.priced else ""]
    return n.why or "; ".join(x for x in said if x)


def _detail(job: dict, n) -> str:
    """The lease's detail: its loads, and for an item the seconds it is planned to run. #1617, #1618."""
    planned = f"an item of up to {ITEM_S:.0f}s" if itemized(job) else ""
    return "; ".join(x for x in (_loads(n), planned) if x)


@contextmanager
def leased(job: dict, pid: int | None = None):
    """Hold the job's lease on its class, beaten every TTL_S/3 while the block runs; yields it, or None at capacity. #1558."""
    from harness import admission, item_lease
    cls, said = needs(job), {}
    # A job a gone worker left running is already loaded; only a new start is admitted. #1558.
    n = admission.need(job) if cls == GPU and pid is None else admission.Need(None, why="not a new gpu load")

    def fits(held):
        lapsed = exclusive._lapsed(c, time.time())
        if lapsed:
            said["why"] = f"gpu lease {lapsed[0]['id']} ({lapsed[0]['item']}) lapsed while its holder still runs"
            return False
        ok, said["why"] = admission.admit(n, held)
        return ok
    with _store() as c:
        got = item_lease.take(c, cls, f"job {label(job['id'])}", job_id=int(job["id"]), pid=pid,
                              priority=int(job.get("priority") or 0), mem_gb=n.gb,
                              fits=fits if cls == GPU and pid is None else None, detail=_detail(job, n))
    if got is None:
        job["refused"] = said.get("why") or f"{cls} is leased to capacity; waits for a free place"
        yield None
        return
    stop = threading.Event()

    def keep():
        ok_at, wait = time.monotonic(), item_lease.TTL_S / 3
        while not stop.wait(wait):
            try:
                with _store() as c:
                    if item_lease.beat(c, got["id"]):
                        ok_at, wait = time.monotonic(), item_lease.TTL_S / 3
                        continue
                why = "its lease lapsed or was released"
            except Exception as exc:  # noqa: BLE001 - a store that will not answer is retried until the deadline
                gone = time.monotonic() - ok_at
                why = f"no lease beat for {gone:.0f}s: {exc}"
                print(f"{time.strftime('%H:%M:%S')} job {job['id']}: lease beat failed: {exc}", flush=True)
                if gone < item_lease.TTL_S * 2 / 3:
                    wait = item_lease.TTL_S / 12
                    continue
            if not stop.is_set():
                job_settle._lease_lost(job, why)
            return

    beating = threading.Thread(target=keep, name=f"lease-{job['id']}", daemon=True)
    beating.start()
    try:
        yield got
    finally:
        stop.set()
        with _store() as c:
            item_lease.release(c, got["id"])




def run_one(job: dict, popen=None) -> dict | None:
    """Run a pending job here under its lease; None when another worker claimed it first or its class is full."""
    log = log_dir() / f"{job['id']}.log"
    # Down before the claim, so no reader ever sees this job running with neither a pid nor a live claimer. #1895.
    job_claim.mark(job["id"])
    try:
        if not _claim(job, log):
            return None
        with leased(job) as lease:
            if lease is None:
                _unclaim(job, job["refused"])
                return None
            return _run_claimed(job, log, popen)
    finally:
        job_claim.clear(job["id"])


def _run_claimed(job: dict, log: Path, popen=None) -> dict | None:
    from harness import job_release
    with _store() as c:
        if job_release.start(c, job, log, stale_schema(job["cwd"] or ".", c)) == job_release.REFUSED:
            return get(job["id"], conn=c) or job
        stale = stale_schema(job["cwd"] or ".", c)
        if stale:
            log.write_text(f"not started: {stale}\n", encoding="utf-8")
            js.move(c, job["id"], RUNNING, FAILED, js.NOT_STARTED, f"not started: {stale}", rc=None,
                    finished_at=time.time())
            c.commit()
            return get(job["id"], conn=c) or job
    env = {**job_procs.job_venv(job["cwd"] or ".", os.environ), JOB_ENV: str(int(job["id"]))}
    env.pop(ITEM_ENV, None)
    if itemized(job):
        env[ITEM_ENV] = f"{ITEM_S:g}"
    job_procs._clear_flags(job["id"])
    popen = popen or _in_group(job)
    # No machine lock here: each command takes it for the part that loads a
    # model, so a job that is downloading does not block a GPU run. #371.
    with open(log, "a", encoding="utf-8") as out:
        try:
            rc = popen(job["argv"], cwd=job["cwd"], stdout=out,
                       stderr=subprocess.STDOUT, env=env).returncode
        except OSError as exc:
            out.write(f"could not start: {exc}\n")
            rc = 127
    job.update(rc=rc, finished=time.strftime(_STAMP))
    if job_settle._settle_exit(job, rc):
        # Left running and unwritten: the store may be migrated past this code; settle closes it. #1506.
        return {**job, "state": RUNNING, "handed_off": True}
    return get(job["id"]) or job




















































def needs(job: dict) -> str:
    """The resource class a job waits for (resources.of). #1153, #1508."""
    return resources.of(job)


def _free(cls: str, live: dict) -> bool:
    """Whether a job of this class may start beside the jobs in `live` (thread -> (class, id)). #1153, #1508."""
    if any(c == DEPLOY for c, _ in live.values()):
        return False
    mine = sum(1 for c, _ in live.values() if c == cls)
    if resources.node_of(cls):
        # A run started by hand holds the node's lease too. #1689.
        from harness import item_lease
        with _store() as c:
            mine = max(mine, len(item_lease.live(c, cls)))
    if cls == GPU:
        # A gpu lease taken outside the queue (with-gpu-lock, soh image) holds the class too. #1619.
        try:
            mine = max(mine, exclusive.gpu_leases())
        except exclusive.StoreDown as exc:
            print(f"{time.strftime('%H:%M:%S')} {exclusive.refuse('worker', exc)}", flush=True)
            return False
    if cls == CLOUD:
        # Cloud evals outside the queue hold cloud slots too. #1135.
        mine = max(mine, sum(exclusive._taken(exclusive.cloud_lock_path(i))
                             for i in range(resources.capacity(CLOUD))))
    return mine < resources.capacity(cls)


def behind(job: dict, conn=None, now: float | None = None) -> str:
    """What a pending job waits behind, e.g. 'merge gate 7087 for 20h': the longest-running job on this machine that holds its class's slots, or a running deploy; '' when none does. #2622"""
    now = time.time() if now is None else now
    cls = needs(job)
    held = [j for j in running_here(conn) if j["id"] != job["id"] and (j["kind"] == DEPLOY or needs(j) == cls)]
    held = [j for j in held if _epoch(j.get("started")) is not None]
    if not held:
        return ""
    top = min(held, key=lambda j: _epoch(j["started"]))
    hours = max(now - _epoch(top["started"]), 0.0) / 3600.0
    return f"{top.get('title') or top.get('requested_by') or top['kind']} {top['id']} for {hours:.0f}h"


def _waits_behind(job: dict, now: float) -> None:
    """Write what a job whose class is full waits behind into its note, once per change. #2622"""
    why = behind(job, now=now)
    if not why or job.get("note") == js.waiting(js.WAITS_BEHIND, why):
        return
    with _store() as c:
        c.execute("UPDATE jobs SET note = ? WHERE id = ? AND state = ?",
                  (js.waiting(js.WAITS_BEHIND, why), int(job["id"]), PENDING))
        c.commit()


def _contended(now: float, job: dict | None = None) -> bool:
    """Whether the contention gate holds GPU jobs, or this deploy, at now. #1509, #1672."""
    from harness import contention, deploy
    with _store() as c:
        since = deploy.waiting_since(c, job["id"])[0] if job is not None and needs(job) == DEPLOY else None
        return not contention.gate(c, now, since=since)[0]


def _admitted(job: dict) -> bool:
    """Whether memory admits a gpu job now; a refused one waits, its note naming the numbers once. #1558."""
    from harness import admission, item_lease
    with _store() as c:
        n = admission.need(job)
        ok, why = admission.admit(n, item_lease.live(c))
        refused = "" if ok else admission.never(n)
        if refused:
            _never_fits(c, job, refused)
            return False
        if not ok and _windowed(job, n):
            job["window"] = ITEM_S
            return True
        if not ok and job.get("note") != js.waiting(js.WAITS_MEMORY, why):
            c.execute("UPDATE jobs SET note = ? WHERE id = ? AND state = ?",
                      (js.waiting(js.WAITS_MEMORY, why), int(job["id"]), PENDING))
            c.commit()
    return ok


def _windowed(job: dict, n) -> bool:
    """Whether a refused gpu item fits once the interactive server's pinned set is released for it. #2100."""
    from harness import capacity, screen_window
    return itemized(job) and capacity.standing_pinned_bytes() > 0 and screen_window.wanted(n.gb)


def _in_window(job: dict, popen=None) -> dict | None:
    """Run one item of a job with the pinned set released for at most ITEM_S; a window that will not open defers it. #2100."""
    from harness import screen_window
    ran, why = None, ""
    try:
        with screen_window.opened(job["window"], f"job {label(job['id'])} ({job.get('title') or 'untitled'})"):
            ran = run_one(job, popen=popen)
    except screen_window.Refused as exc:
        why = f"waits for a window: {exc}"
    if ran is None:
        with _store() as c:
            c.execute("UPDATE jobs SET note = ?, not_before = ? WHERE id = ? AND state = ?",
                      (why or job.get("refused") or job.get("note") or "", time.time() + screen_window.DRAIN_S,
                       int(job["id"]), PENDING))
            c.commit()
    return ran


def _never_fits(c, job: dict, why: str) -> None:
    """Fail a pending job whose models can never be admitted here, naming why and how to run it, with one alert. #1926."""
    from harness import paused_jobs
    if not js.move(c, job["id"], PENDING, FAILED, js.NEVER_FITS, f"refused: {why}", finished_at=time.time()):
        return
    c.commit()
    line = f"job {label(job['id'])} ({job.get('title') or 'untitled'}) refused, never started: {why}"
    print(f"{time.strftime('%H:%M:%S')} {line}", flush=True)
    paused_jobs._alert(line)


def _on_node(job: dict, cls: str) -> bool:
    """Whether the node a job's class is on admits it now by its own report; a refused one waits, its note naming why. #1689."""
    from evals import run
    from harness import node_state
    args = run.queued_args(job.get("argv") or [])
    _, held = node_state.placed(run.split_candidates(getattr(args, "candidates", "") or "")) if args else ("", [])
    ok, why = node_state.admits(resources.node_of(cls), held)
    if not ok and job.get("note") != js.waiting(js.WAITS_NODE, why):
        with _store() as c:
            c.execute("UPDATE jobs SET note = ? WHERE id = ? AND state = ?",
                      (js.waiting(js.WAITS_NODE, why), int(job["id"]), PENDING))
            c.commit()
    return ok


def _affine(job: dict, rest: list[dict], blocked) -> dict:
    """The first gpu job at job's priority whose models are all resident, job itself first; else job. #1617."""
    from harness import admission
    held = admission._resident()

    def loaded(j):
        n = admission.need(j, resident=lambda: held)
        return n.gb == 0.0 and bool(n.resident)
    same = [j for j in rest if needs(j) == GPU and int(j.get("priority") or 0) == int(job.get("priority") or 0)]
    return next((j for j in [job, *same] if (j is job or not blocked(j)) and loaded(j)), job)


def _startable(live: dict, now: float) -> tuple[dict, str] | None:
    """The first ready job, in run order, whose lock class is free; a GPU job or deploy only past the contention gate. #1153, #1509."""
    from harness import contention, disk_clients
    queue_pause.preempt_turn(now)
    started, held, deploy_held = {i for _, i in live.values()}, [], False
    jobs = [j for j in ready(now=now) if j["id"] not in started and disk_clients.passes(j)]

    def blocked(job) -> bool:
        if not contention.batch(job):
            return False
        if needs(job) == DEPLOY:
            return _contended(now, job)
        if not held:
            held.append(_contended(now))
        return held[0]
    for at, job in enumerate(jobs):
        cls = needs(job)
        if deploy_held and contention.batch(job):
            continue
        if resources.node_of(cls):
            # A node's work loads nothing here, so this machine's contention and memory never hold it. #1689.
            if _free(cls, live) and _on_node(job, cls):
                return job, cls
            continue
        if cls in (GPU, DEPLOY) and blocked(job):
            # A deploy held for idle lanes waits on client traffic; a job a client waits on is that traffic. #2339.
            deploy_held = deploy_held or cls == DEPLOY
            continue
        if cls == DEPLOY:
            # A ready deploy takes the whole machine, or waits for it and nothing new starts ahead of it. #1506, #2455.
            return (job, cls) if queue_pause.claim_for_deploy(job, live, now) else None
        if cls == GPU and _free(cls, live) and (pick := _affine(job, jobs[at + 1:], blocked)) is not job \
                and _admitted(pick):
            return pick, cls
        free = _free(cls, live)
        if free and (cls != GPU or _admitted(job)):
            return job, cls
        if not free:
            _waits_behind(job, now)
    return None


def run_pending(popen=None, gate=lambda: (True, ""), clock=time.time, watch: float = WATCH_S) -> list[dict]:
    """Work the queue while the gate stays open: one GPU job, and cloud evals beside it in free cloud slots. #1153."""
    fd = _runner_lock()
    if fd is None:
        return []
    with _store() as c:
        refused = store_home.refused(c)
    if refused:
        print(f"{time.strftime('%H:%M:%S')} {refused}", flush=True)
        exclusive._release(fd)
        os.close(fd)
        return []
    done, errors, live = [], [], {}
    finished, handed = threading.Event(), threading.Event()

    def work(job):
        try:
            ran = _in_window(job, popen) if job.get("window") else run_one(job, popen=popen)
            if ran is not None:
                done.append(ran)
                if ran.get("handed_off"):
                    handed.set()
        except BaseException as exc:  # noqa: BLE001 - raised again once the other jobs finish
            errors.append(exc)
        finally:
            finished.set()

    try:
        for job in job_settle._recover():
            t = threading.Thread(target=job_settle._watch_left, args=(job, watch), name=f"left-{job['id']}", daemon=True)
            live[t] = (needs(job), job["id"])
            t.start()
        while True:
            finished.clear()
            live = {t: c for t, c in live.items() if t.is_alive()}
            # Nothing starts beside a deploy, and once it migrates this release's store reads are refused. #1795.
            deploying = any(c == DEPLOY for c, _ in live.values())
            if not deploying:
                queue_pause.upkeep(clock())
            nxt = None if errors or handed.is_set() or deploying else _startable(live, clock())
            if nxt is not None and gate()[0]:
                t = threading.Thread(target=work, args=(nxt[0],), name=f"job-{nxt[0]['id']}")
                live[t] = (nxt[1], nxt[0]["id"])
                t.start()
                continue
            if not live:
                if errors:
                    raise errors[0]
                return done
            finished.wait(watch)
    finally:
        for t in live:
            t.join()
        exclusive._release(fd)
        os.close(fd)


def link_run(conn, run_id: int, environ=None) -> bool:
    """Stamp a stored run with the job that produced it, if a job did. #418."""
    key = _key((environ if environ is not None else os.environ).get(JOB_ENV, ""))
    if key is None or run_id is None:
        return False
    if not conn.execute("SELECT 1 FROM jobs WHERE id = ?", (key,)).fetchone():
        return False
    conn.execute("UPDATE runs SET job_id = ? WHERE id = ?", (key, run_id))
    conn.commit()
    return True


_LOGGED_RUN = re.compile(r"^artifacts \+ results\.json in (.+?)(?:; stored as run \d+)?$",
                         re.M)


def import_json(conn) -> dict:
    """Once, at migration: pre-#418 job files into rows, ids kept, files left. #418."""
    from harness import runs
    src = paths.home() / "queue" / "jobs"
    got = {"imported": 0, "skipped": 0, "linked": 0}
    if not src.is_dir():
        return got
    machine = _machine(conn)
    for f in sorted(src.glob("*.json")):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
            key = int(j["id"])
        except (OSError, ValueError, KeyError, TypeError):
            got["skipped"] += 1
            continue
        if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (key,)).fetchone():
            got["skipped"] += 1
            continue
        added = _epoch(j.get("added")) or f.stat().st_mtime
        conn.execute(
            "INSERT INTO jobs (id, title, kind, output, priority, argv, cwd, "
            "state, created_at, started_at, finished_at, rc, log, note, "
            "requested_by, machine_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, j.get("title") or "", j.get("kind") or "command",
             j.get("output") or "", int(j.get("priority") or 0),
             json.dumps(list(j.get("argv") or [])), j.get("cwd") or "",
             j.get("state") or PENDING, added, _epoch(j.get("started")),
             _epoch(j.get("finished")), j.get("rc"), j.get("log") or "",
             j.get("note") or "", "migration", machine))
        got["imported"] += 1
        log = Path(j.get("log") or "")
        try:
            text = log.read_text(encoding="utf-8", errors="replace") if j.get("log") else ""
        except OSError:
            text = ""
        for outdir in _LOGGED_RUN.findall(text):
            where = Path(j.get("cwd") or ".") / outdir.strip()
            got["linked"] += conn.execute(
                "UPDATE runs SET job_id = ? WHERE path = ? AND job_id IS NULL",
                (key, runs.path_key(where))).rowcount
    from harness import store
    if store.backend() == store.POSTGRES:
        conn.execute("SELECT setval(pg_get_serial_sequence('jobs', 'id'), "
                     "COALESCE((SELECT MAX(id) FROM jobs), 1))")
    return got


def serve(poll: float = 30.0, sleep=time.sleep, popen=None,
          gate_fn=None, forever=True, clock=time.time) -> None:
    """The worker service: check the gate every `poll` seconds, run what waits."""
    from harness import canary, disk_clients, paused_jobs
    from harness.commands import loop_steps
    gate_fn = gate_fn or gate
    said = ""
    while True:
        queue_pause.settle_deploys()
        queue_pause.preempt_turn(clock())
        queue_pause.upkeep(clock())
        disk_clients.refuse_below_floor(clock())
        paused_jobs.turn(clock())
        loop_steps.turn()
        canary.turn(clock())
        try:
            waiting = ready(now=clock())
        except RuntimeError as exc:
            # A deploy migrated the store past this worker's code; its switch reloads the worker. #1506.
            print(f"{time.strftime('%H:%M:%S')} waiting for a reload: {exc}", flush=True)
            waiting = []
        if waiting:
            ok, why = gate_fn()
            if why != said:
                print(f"{time.strftime('%H:%M:%S')} {'running' if ok else 'waiting'}: {why}",
                      flush=True)
                said = why
            if ok:
                ran = run_pending(popen=popen, gate=gate_fn, clock=clock)
                for j in ran:
                    print(f"{time.strftime('%H:%M:%S')} {j['id']} {j['state']} "
                          f"rc={j['rc']} {j['title']}", flush=True)
                if ran:
                    continue
        if not forever:
            return
        sleep(poll)


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["quiesce"]:
        from harness import quiesce as _quiesce
        sys.exit(_quiesce.cli())
    if sys.argv[1:] == ["hold-for-deploy"]:
        print("\n".join(queue_pause.hold_for_deploy(holder=queue_hold.from_env())), flush=True)
        sys.exit(0)
    if sys.argv[1:] == ["release-for-deploy"]:
        print(queue_pause.release_for_deploy(), flush=True)
        sys.exit(0)
    from harness import store
    store.pool_service()
    serve(poll=float(os.environ.get("LH_QUEUE_POLL", "30")))


def confirm_jobs(conn, vid: int, states: tuple) -> list[dict]:
    """The jobs of this machine that run `adopt --confirm VID` in `states`, whichever release's python their argv names. #2201."""
    from harness import machine_scope
    here, args = machine_scope.here(conn, "jobs.twin")
    marks = ",".join("?" * len(states))
    tail = ["adopt", "--confirm", str(int(vid))]
    out = []
    for r in conn.execute(f"SELECT id, argv, state FROM jobs WHERE state IN ({marks}) AND argv LIKE ? AND {here} ORDER BY id",
                          (*states, f'%"--confirm", "{int(vid)}"]', *args)):
        words = json.loads(r["argv"]) if isinstance(r["argv"], str) else list(r["argv"])
        if [str(w) for w in words[-3:]] == tail:
            out.append({"id": r["id"], "state": r["state"]})
    return out


def titled_jobs(conn, prefix: str, states: tuple) -> list[dict]:
    """The jobs of this machine in `states` whose title starts with `prefix`. #2472."""
    from harness import machine_scope
    here, args = machine_scope.here(conn, "jobs.twin")
    marks = ",".join("?" * len(states))
    return [{"id": r["id"], "state": r["state"]}
            for r in conn.execute(f"SELECT id, state FROM jobs WHERE state IN ({marks}) AND substr(title, 1, ?) = ? AND {here} "
                                  "ORDER BY id", (*states, len(prefix), prefix, *args))]


def live_confirms(conn, vid: int, mine: int | None = None) -> list[dict]:
    """Pending or running confirmations of `vid` other than job `mine`: at most one is ever live. #2201."""
    return [j for j in confirm_jobs(conn, vid, (PENDING, RUNNING)) if j["id"] != mine]


def confirm_counts(conn, states: tuple) -> dict:
    """{verdict id: jobs} of this machine's `adopt --confirm` jobs in `states`. #2201."""
    from harness import machine_scope
    here, args = machine_scope.here(conn, "jobs.twin")
    marks = ",".join("?" * len(states))
    out: dict = {}
    for r in conn.execute(f"SELECT argv FROM jobs WHERE state IN ({marks}) AND argv LIKE ? AND {here}",
                          (*states, '%"--confirm", "%', *args)):
        words = json.loads(r["argv"]) if isinstance(r["argv"], str) else list(r["argv"])
        if len(words) > 2 and words[-2] == "--confirm" and str(words[-1]).isdigit():
            out[int(words[-1])] = out.get(int(words[-1]), 0) + 1
    return out
