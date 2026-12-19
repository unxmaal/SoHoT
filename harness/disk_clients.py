"""Which jobs a monit disk pause lets start: a client's, above a hard free-space floor, and the client job it fails fast below it (#2494)."""
from __future__ import annotations

import time

from harness import contention, cuts, job_state as js, monitor, queue_hold, queue_pause



def queued_lanes() -> tuple:
    """The serving lanes whose jobs are queued for a client, so a disk pause can hold them."""
    from harness import screen
    return screen.MEDIA_LANES


def held() -> dict | None:
    """The volume a monit disk pause waits on, None when the queue is not paused or an owner's pause holds it."""
    return queue_hold.disk_of(queue_pause.body() or "")


def free() -> float | None:
    rec = held()
    return queue_hold.free_gib(rec["path"]) if rec is not None else None


def client(job: dict) -> bool:
    return not contention.batch(job)


def admits(job: dict) -> bool:
    """Whether the disk pause lets this job start: a client's, while the volume has room over the hard floor."""
    room = free()
    return client(job) and room is not None and room >= monitor.DISK_CLIENT_FLOOR_GIB


def waiting(jobs: list[dict]) -> bool:
    return held() is not None and any(admits(j) for j in jobs)


def passes(job: dict) -> bool:
    """Whether a job may start under the queue's pause as far as this module says: always when no disk pause holds it."""
    from harness import workqueue as wq
    return held() is None or wq.needs(job) == wq.DEPLOY or admits(job)


def note() -> str:
    """The queue pause in a line for a serving lane it holds, '' when the queue is not paused."""
    return queue_hold.why_paused(queue_pause._pause_flag()) if queue_pause.paused() else ""


def refuse_below_floor(now: float | None = None) -> list[str]:
    """Fail each pending client job at once while a disk pause holds the volume under the hard floor; one line each."""
    from harness import paused_jobs, workqueue as wq
    room = free()
    if room is None or room >= monitor.DISK_CLIENT_FLOOR_GIB:
        return []
    said = []
    with wq._store() as c:
        for job in [j for j in wq.ready(c, time.time() if now is None else now) if client(j)]:
            why = (f"refused: the disk is full, {room} GiB free under the {monitor.DISK_CLIENT_FLOOR_GIB} GiB a client's "
                   f"job needs; free space on {held()['path']} and add it again")
            if js.move(c, job["id"], js.PENDING, js.FAILED, js.DISK_LOW, why, finished_at=time.time()):
                c.commit()
                said.append(f"job {wq.label(job['id'])} ({job.get('title') or 'untitled'}) {why}")
                cuts.cut("monitor_disk_client_floor", said[-1], dropped=1)
    for line in said:
        print(f"{time.strftime('%H:%M:%S')} {line}", flush=True)
        paused_jobs._alert(line)
    return said
