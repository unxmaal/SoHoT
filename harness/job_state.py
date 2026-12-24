"""Queue job state: the legal moves of jobs.state, each one compare-and-swap on the state it leaves (#1728)."""
from __future__ import annotations

PENDING, RUNNING, DONE, FAILED = "pending", "running", "done", "failed"
CANCELLED = "cancelled"
#: A job whose command paused on request with its work checkpointed (evals.watch.PAUSED). #1357.
PAUSED = "paused"

#: Why a job holds its state: jobs.reason, written with the state by every move.
ADDED = "added"
CLAIMED = "claimed"
UNCLAIMED = "unclaimed"
NEXT_ITEM = "next_item"
DEPLOY_PAUSE = "deploy_pause"
SERVING_PAUSE = "serving_pause"
CONTENTION_PAUSE = "contention_pause"
#: A running job stopped itself because its gpu lease went from under it; it resumes under a new one. #2588.
LEASE_LOST = "lease_lost"
DEPLOY_STOP = "deploy_stop"
WORKER_GONE = "worker_gone"
EXITED = "exited"
NOT_STARTED = "not_started"
INTERRUPTED = "interrupted"
CHECKPOINTED = "checkpointed"
CONTINUED = "continued"
CANCEL = "cancel"
SUPERSEDED = "superseded"
DEPLOYED = "deployed"
DEPLOY_FAILED = "deploy_failed"
HANDED_OFF = "handed_off"
MEMORY_PAUSE = "memory_pause"
QUEUE_PAUSE = "queue_pause"
RESUMED = "resumed"
EXPIRED = "expired"
NEEDS_OWNER = "needs_owner"
#: Built by a release that can no longer run it, and the linked release refuses its command. #1788.
RELEASE_REFUSED = "release_refused"
#: Its models need more than this machine ever admits beside its reserve and held set; refused, never started. #1926.
NEVER_FITS = "never_fits"
#: A client's job refused while a disk pause holds the volume under the client floor; it writes little, but not into a full disk. #2494.
DISK_LOW = "disk_low"
#: A deploy the scheduler could not give the whole machine within deploy_quiesce_timeout; failed before it started. #2455.
NOT_QUIESCED = "not_quiesced"
#: What a pending job's note starts with while it waits on memory or on its node; waiting() writes it, demand reads it.
WAITS_MEMORY, WAITS_NODE = "waits for memory", "waits for its node"
#: What a pending job's note starts with while the running jobs hold every slot of its class; workqueue.behind names them. #2622
WAITS_BEHIND = "waits behind"


def waiting(kind: str, why: str) -> str:
    return f"{kind}: {why}"

#: (state it leaves, state it enters) -> the reasons that move may carry. Nothing leaves done, failed or cancelled; paused leaves only by paused_jobs.settle or a cancel (#1764).
MOVES: dict[tuple[str, str], frozenset[str]] = {
    (PENDING, RUNNING): frozenset({CLAIMED}),
    (PENDING, CANCELLED): frozenset({CANCEL, SUPERSEDED, EXPIRED}),
    (PENDING, FAILED): frozenset({NEVER_FITS, DISK_LOW, NOT_QUIESCED}),
    (RUNNING, PENDING): frozenset({UNCLAIMED, NEXT_ITEM, DEPLOY_PAUSE, SERVING_PAUSE, CONTENTION_PAUSE, LEASE_LOST, DEPLOY_STOP, WORKER_GONE}),
    (RUNNING, DONE): frozenset({EXITED, DEPLOYED}),
    (RUNNING, FAILED): frozenset({EXITED, NOT_STARTED, INTERRUPTED, DEPLOY_FAILED, RELEASE_REFUSED}),
    (RUNNING, PAUSED): frozenset({CHECKPOINTED, CONTINUED, MEMORY_PAUSE, QUEUE_PAUSE}),
    (RUNNING, CANCELLED): frozenset({CANCEL}),
    (PAUSED, PENDING): frozenset({RESUMED}),
    (PAUSED, FAILED): frozenset({EXPIRED, NEEDS_OWNER}),
    (PAUSED, CANCELLED): frozenset({CANCEL, SUPERSEDED}),
}

#: The flag files beside a running job's pid file (job_procs._pids), read only to choose its exit move.
CANCEL_FLAG, STOP_FLAG, ITEM_FLAG, DEPLOY_FLAG, SERVING_FLAG, LEASE_FLAG = "cancel", "stopped", "item", "deploy", "serving", "lease"
FLAGS = (CANCEL_FLAG, STOP_FLAG, ITEM_FLAG, DEPLOY_FLAG, SERVING_FLAG, LEASE_FLAG)

#: The columns a move may set beside state, reason and note.
_COLUMNS = frozenset({"started_at", "finished_at", "rc", "log", "argv", "machine_id"})


class IllegalMove(ValueError):
    """A job state write the transition table refuses."""


def refused(frm: str, to: str, reason: str) -> str:
    """Why a job may not move from `frm` to `to` for `reason`, or '' if it may."""
    allowed = MOVES.get((frm, to))
    if allowed is None:
        return f"no job moves from {frm or 'nothing'} to {to}"
    if reason not in allowed:
        return f"{reason or 'no reason'} does not move a job from {frm} to {to}; it may for {', '.join(sorted(allowed))}"
    return ""


def move(conn, job_id, frm: str, to: str, reason: str, note: str | None = None,
         where: str = "", args: tuple = (), **cols) -> bool:
    """Move job_id from `frm` to `to` in one UPDATE guarded by state = frm; True when this writer won. Does not commit."""
    why = refused(frm, to, reason)
    if why:
        raise IllegalMove(why)
    unknown = set(cols) - _COLUMNS
    if unknown:
        raise IllegalMove(f"a move does not set {', '.join(sorted(unknown))}")
    sets, vals = [], []
    if note is not None:
        sets.append("note = ?")
        vals.append(note)
    for k, v in cols.items():
        sets.append(f"{k} = ?")
        vals.append(v)
    more, tail = "".join(f", {s}" for s in sets), f" AND {where}" if where else ""
    sql = f"UPDATE jobs SET state = ?, reason = ?{more} WHERE id = ? AND state = ?{tail}"
    won = conn.execute(sql, (to, reason, *vals, int(job_id), frm, *args)).rowcount == 1
    if won:
        _record_run(conn, int(job_id), frm, to, cols.get("finished_at"))
    return won


def _record_run(conn, job_id: int, frm: str, to: str, finished) -> None:
    """Keep every run of a job: a claim opens a job_runs row, leaving running closes it, so a restart cannot erase the run before. #2452."""
    import time
    if to == RUNNING and frm != RUNNING:
        conn.execute("INSERT INTO job_runs (job_id, started_at) SELECT id, started_at FROM jobs "
                     "WHERE id = ? AND started_at IS NOT NULL", (job_id,))
    elif frm == RUNNING and to != RUNNING:
        conn.execute("UPDATE job_runs SET finished_at = ? WHERE job_id = ? AND finished_at IS NULL",
                     (time.time() if finished is None else finished, job_id))


def signalled(rc) -> bool:
    """Whether rc says a signal ended the process, raw or as a shell's 128 + signal; its checkpoint survives it. #2273."""
    return rc is not None and (rc < 0 or rc > 128)


def exit_move(rc, flags, handed_off: bool = False, contended: bool = False) -> tuple[str, str]:
    """(state, reason) a running job's exit moves it to: cancel > deploy stop > deploy hand-off > rc, then item > deploy pause > contention."""
    from evals import watch
    if CANCEL_FLAG in flags:
        return CANCELLED, CANCEL
    if STOP_FLAG in flags:
        return PENDING, DEPLOY_STOP
    if handed_off:
        return RUNNING, HANDED_OFF
    if rc == 0:
        return DONE, EXITED
    if rc != watch.PAUSED and not (signalled(rc) and flags & {ITEM_FLAG, DEPLOY_FLAG, SERVING_FLAG, LEASE_FLAG}):
        return FAILED, EXITED
    if ITEM_FLAG in flags:
        return PENDING, NEXT_ITEM
    if DEPLOY_FLAG in flags:
        return PENDING, DEPLOY_PAUSE
    if SERVING_FLAG in flags:
        return PENDING, SERVING_PAUSE
    if LEASE_FLAG in flags:
        return PENDING, LEASE_LOST
    if contended:
        return PENDING, CONTENTION_PAUSE
    return PAUSED, CHECKPOINTED


def gone_move(flags, resumable: bool) -> tuple[str, str]:
    """(state, reason) for a running job whose worker and process are gone: cancel > deploy stop > resume > interrupted."""
    if CANCEL_FLAG in flags:
        return CANCELLED, CANCEL
    if STOP_FLAG in flags:
        return PENDING, DEPLOY_STOP
    if resumable:
        return PENDING, WORKER_GONE
    return FAILED, INTERRUPTED


def add_owned(conn, jobs: list[tuple[list, dict]], own, add=None):
    """Queue (argv, workqueue.add kwargs) jobs and `own(rows)`'s owner row in one transaction; own returns None to keep neither. #1755, #1756."""
    from harness import workqueue
    put = add or workqueue.add
    conn.commit()
    try:
        rows = [put(argv, **kw, conn=conn, commit=False) for argv, kw in jobs]
        owner = own(rows)
    except BaseException:
        conn.rollback()
        raise
    if owner is None:
        conn.rollback()
        return None, []
    conn.commit()
    return owner, rows
