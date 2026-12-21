"""The queue's pause flag, a deploy's hold on the queue for its install, and the worker's deploy turn. #1675, #1902."""
from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path

from harness import job_claim, job_procs, job_settle, job_state as js, paths, queue_hold, resources


def _pause_flag() -> Path:
    from harness import workqueue as wq
    return wq.root() / "paused"


def paused() -> bool:
    return _pause_flag().exists()


def pause(why: str = "", holder: int | None = None, disk: str | None = None, deploy: int | bool | None = None) -> None:
    """Pause the queue; a holder pid ends it with that process, a disk path once that volume has room again. #1760, #2066."""
    _pause_flag().write_text(queue_hold.text(why, holder, disk=disk, deploy=deploy), encoding="utf-8")


def body() -> str | None:
    """The pause flag's text, None when the queue is not paused; an empty flag still pauses it. #2064."""
    try:
        return _pause_flag().read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def resume() -> None:
    _pause_flag().unlink(missing_ok=True)


def _held_flag() -> Path:
    from harness import workqueue as wq
    return wq.root() / "paused.deploy"


def deploy_held() -> str:
    """Why a pending deploy cannot start until someone acts, or '': deploys paused, or a queue pause the gate keeps it behind. #2083."""
    from harness import deploy
    if deploy.paused():
        return "deploys are paused (soh deploy resume)"
    got = body()
    if got is None or _held_flag().exists() or queue_hold.disk_of(got) is not None:
        return ""
    return queue_hold.why_paused(_pause_flag())


def paused_for_deploy(environ=None) -> bool:
    """Whether a due deploy or a client's waiting job asked this queued job to pause, so the worker re-pends it rather than it queueing a continuation. #1675, #2322."""
    from harness import workqueue as wq
    key = wq._key((environ if environ is not None else os.environ).get(wq.JOB_ENV, ""))
    return key is not None and (job_procs._deploy_flag(key).exists() or job_procs._serving_flag(key).exists())


def hold_for_deploy(grace: float | None = None, stop=None, tree=None, stop_rest=None, holder=None) -> list[str]:
    """LH_DEPLOY_DURING_SWEEP: pause the queue for the install, then stop each job running here, every process under it, to resume after. #1675."""
    said = queue_hold.lift([_held_flag(), _pause_flag()])
    if not paused():
        # The marker goes down before the pause it marks, so no death between them leaves an owner-looking pause. #1754.
        text = queue_hold.text(f"held for a deploy by pid {holder or os.getpid()}", holder, deploy=True)
        _held_flag().write_text(text, encoding="utf-8")
        _pause_flag().write_text(text, encoding="utf-8")
        said.append("queue held for the deploy; it is released when the install ends")
    elif _held_flag().exists():
        said.append("queue already held for a deploy; it is released when the install ends")
    else:
        said.append("queue was already paused by its owner and stays paused after the deploy (soh jobs resume)")
    return said + stop_running(grace, stop, tree, stop_rest)


def stop_running(grace: float | None = None, stop=None, tree=None, stop_rest=None, only=None, why: str = "a deploy") -> list[str]:
    """Stop each job running here but a deploy (or just those of `only`), every process under it, and re-pend it to resume after `why`. #1675, #2322, #2339."""
    from harness import contention, executors, sweep_guard, workqueue as wq
    grace = wq.CANCEL_GRACE_S if grace is None else grace
    said = []
    for job in wq.running_here():
        if job["kind"] == resources.DEPLOY or not contention.batch(job) or (only is not None and job["id"] not in only):
            continue
        # A job its worker claimed just before the pause starts in a moment; it is stopped with the rest. #1895.
        pid = job_claim.await_pid(job["id"], grace)
        if pid is None:
            continue
        # Snapshot first: a process measure started in its own session is not in the job's group.
        procs = (tree or job_procs._tree)(pid)
        under = [{"pid": p} for p, _ in procs if p != pid]
        job_procs._stop_flag(job["id"]).write_text(json.dumps({"at": time.strftime(wq._STAMP), "argv": _stopped_argv(
            job, {p for p, _ in procs})}), encoding="utf-8")
        how = (stop or executors.for_job(job).stop)(pid, grace)
        rest = [r for r in under if job_procs.alive(r["pid"])]
        left = (stop_rest or sweep_guard.stop)(rest, grace=grace, alive=job_procs.alive) if rest else []
        with wq._store() as c:
            _repend_stopped(c, job, why)
        tail = f"; pid(s) {', '.join(map(str, left))} outlived SIGKILL" if left else ""
        said.append(f"job {job['id']} stopped for {'the deploy' if why == 'a deploy' else why} ({how}); it resumes after it{tail}")
    return said


def _repend_stopped(c, job: dict, why: str = "a deploy") -> bool:
    """A running job a deploy stopped waits again, resumed where it stopped when it can be; False when its exit was recorded first. #1675."""
    from harness import workqueue as wq
    try:
        said = json.loads(job_procs._stop_flag(job["id"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        said = {}
    argv = (said.get("argv") if isinstance(said, dict) else None) or job_settle._resumed(c, job) or list(job["argv"])
    moved = js.move(c, job["id"], js.RUNNING, js.PENDING, js.DEPLOY_STOP,
                    f"stopped for {why} at {time.strftime(wq._STAMP)}; resumes after it",
                    finished_at=wq._epoch(job.get("finished")) or time.time(), argv=json.dumps(argv))
    c.commit()
    return moved


def release_for_deploy() -> str:
    """Lift the hold hold_for_deploy set, whatever the install did; an owner's pause, or one set since, stays. #1675."""
    return queue_hold.release(_held_flag(), _pause_flag())


def _stopped_argv(job: dict, pids: set) -> list[str] | None:
    """The argv that resumes a bare eval job from the one run its processes were writing, or None. #1675."""
    from harness import run_state, sweep_guard
    if "evals.run" not in [str(a) for a in job["argv"]]:
        return None
    outs = set()
    for path in sorted(paths.runs().glob(f"*/{sweep_guard.PROGRESS}")):
        got = run_state.of(path.parent, alive=lambda pid, pgid, started="": sweep_guard._pid(pid) in pids)
        if got.name in run_state.LIVE and sweep_guard._pid(got.progress.get("pid")) in pids:
            outs.add(path.parent)
    return job_settle.resume_argv(job["argv"], outs.pop()) if len(outs) == 1 else None


def _ask_pause(busy: list, sig, evals, why: str, flag_of=job_procs._deploy_flag) -> list[str]:
    """Ask each eval under each job of `busy`, once, to pause at its next case; the job then waits to resume, for the reason `flag_of` names. #1672, #2339, #2322."""
    said = []
    for job in busy:
        pid, flag = job_procs._pid_of(job["id"]), flag_of(job["id"])
        asked = {p for f in (job_procs._deploy_flag(job["id"]), job_procs._serving_flag(job["id"]))
                 if f.exists() for p in f.read_text(encoding="utf-8").split()}
        fresh = [p for p in (evals or job_procs._evals_in)(pid) if str(p) not in asked] if pid is not None else []
        for p in fresh:
            try:
                os.kill(p, sig)
            except OSError as exc:
                said.append(f"job {job['id']}: eval {p} not asked to pause: {exc}")
                continue
            asked.add(str(p))
            said.append(f"job {job['id']}: eval {p} asked to pause at its next case for {why}")
        if asked and (fresh or not flag.exists()):
            flag.write_text(" ".join(sorted(asked)), encoding="utf-8")
    return said


def ask_batch_to_pause(skip=None, evals=None, signal_=None, why: str = "a deploy") -> list[str]:
    """Each running measurement job here but `skip` is asked to pause at its next case, as a due deploy asks; the job then waits to resume. #2553."""
    from harness import hold, workqueue as wq
    sig = signal_ if signal_ is not None else getattr(signal, "SIGUSR1", None)
    if sig is None:
        return []
    with wq._store() as c:
        busy = [j for j in wq.running_here(c) if hold.measurement(j) and str(j["id"]) != str(skip)]
    return _ask_pause(busy, sig, evals, why)


def preempt_for_deploy(now: float | None = None, evals=None, signal_=None) -> list[str]:
    """A due deploy asks each running measurement job's evals here to pause at their next case; the job then waits to resume. #1672."""
    from harness import hold, workqueue as wq
    sig = signal_ if signal_ is not None else getattr(signal, "SIGUSR1", None)
    if sig is None or deploy_held():
        return []
    with wq._store() as c:
        if not any(j["kind"] == resources.DEPLOY and wq.due(j, now) for j in wq.pending(c)):
            (wq.root() / "loop-yield").unlink(missing_ok=True)
            return []
        busy = [j for j in wq.running_here(c) if hold.measurement(j)]
    return _ask_pause(busy, sig, evals, "the pending deploy") + _ask_loop(sig, evals or job_procs._evals_in, now)


def preempt_for_serving(now: float | None = None, evals=None, signal_=None, stop=None, tree=None, stop_rest=None) -> list[str]:
    """A job a client waits on, queued behind a running batch measurement, asks it to pause at its next case; past SERVING_YIELD_S it stops it to resume after. #2339."""
    from harness import contention, cuts, hold, workqueue as wq
    now = time.time() if now is None else now
    sig = signal_ if signal_ is not None else getattr(signal, "SIGUSR1", None)
    with wq._store() as c:
        waiting = [j for j in wq.pending(c) if wq.due(j, now) and not contention.batch(j) and wq.needs(j) == wq.GPU]
        running = wq.running_here(c)
    busy = [j for j in running if contention.batch(j) and wq.needs(j) == wq.GPU and hold.measurement(j)]
    if not waiting or not busy or not wq.gate()[0]:
        return []
    said = _unstartable(waiting, busy)
    if said is not None:
        return said
    said = _ask_pause(busy, sig, evals, "a client's waiting job", job_procs._serving_flag) if sig is not None else []
    since = min(wq._epoch(j["added"]) or now for j in waiting)
    if now - since >= contention.SERVING_YIELD_S:
        cuts.cut("serving_yield", "a batch measurement stopped for a client's waiting job", dropped=len(busy))
        said += stop_running(stop=stop, tree=tree, stop_rest=stop_rest, only={j["id"] for j in busy}, why="a client's waiting job")
    return said


def _unstartable(waiting: list[dict], busy: list[dict]) -> list[str] | None:
    """None when a waiting client job would be admitted once `busy` stops; else why none would, noted once on the first, so the batch job keeps running. #2451."""
    from harness import admission, item_lease, job_state as js, workqueue as wq
    ids = {int(j["id"]) for j in busy}
    with wq._store() as c:
        held = item_lease.live(c)
        freed = [h for h in held if h.get("job_id") is not None and int(h["job_id"]) in ids]
        rest = [h for h in held if h not in freed]
        gb = sum(float(h.get("mem_gb") or 0.0) for h in freed)
        reasons = []
        for job in waiting:
            n = admission.need(job)
            ok, why = admission.admit(n, rest, freed_gb=gb)
            if ok and not admission.never(n):
                return None
            reasons.append(js.waiting(js.WAITS_MEMORY, admission.never(n) or why))
        first = waiting[0]
        if (first.get("note") or "") == reasons[0]:
            return []
        c.execute("UPDATE jobs SET note = ? WHERE id = ? AND state = ?", (reasons[0], int(first["id"]), wq.PENDING))
        c.commit()
    return [f"job {wq.label(first['id'])}: {reasons[0]}; job(s) {', '.join(wq.label(i) for i in sorted(ids))} keep running"]


def _loop_pid() -> int | None:
    """The pid of the live discover loop that offers to yield at its next checkpoint on SIGUSR1, or None. #1675, #2322."""
    from harness import heartbeat, sweep_guard
    beat = heartbeat.read() or {}
    if beat.get("state") != heartbeat.RUNNING or not beat.get(heartbeat.YIELDS) or not hasattr(signal, "SIGUSR1"):
        return None
    return next((r["pid"] for r in sweep_guard.running(paths.home())
                 if r["what"] == "discover loop" and r["pid"] == beat.get("pid")), None)


def _loop_asked(pid: int) -> tuple[float, bool] | None:
    """(when the deploy asked this loop to yield, whether the bound's cut is recorded), None when it has not asked. #2322."""
    from harness import workqueue as wq
    try:
        who, at, *cut = (wq.root() / "loop-yield").read_text(encoding="utf-8").split()
        got = (float(at), bool(cut))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return 0.0, True  # a flag nothing can read is asked long ago, so the deploy stops the loop rather than wait on it
    return got if who == str(pid) else None


def loop_wait(now: float | None = None) -> str:
    """Why a due deploy waits for the discover loop to reach its checkpoint, '' once it has yielded or LOOP_YIELD_S has passed since it was asked. #2322."""
    from harness import contention
    now = time.time() if now is None else now
    pid = _loop_pid()
    if pid is None:
        return ""
    asked = _loop_asked(pid)
    left = contention.LOOP_YIELD_S - (0.0 if asked is None else now - asked[0])
    return f"waiting up to {max(left, 0) / 60:.0f} min for the discover loop (pid {pid}) to yield at its next checkpoint" if left > 0 else ""


def _ask_loop(sig, evals, now: float | None = None) -> list[str]:
    """The scheduled sweep yields at its next checkpoint, its evals pause after their case, and it goes on on the new release; past LOOP_YIELD_S the deploy stops it as before. #1675, #2322."""
    from harness import contention, cuts, workqueue as wq
    now = time.time() if now is None else now
    pid = _loop_pid()
    if pid is None:
        return []
    said, flag, asked = [], wq.root() / "loop-yield", _loop_asked(pid)
    if asked is None:
        flag.write_text(f"{pid} {now}", encoding="utf-8")
        said.append(f"discover loop {pid} asked to yield at its next checkpoint for the pending deploy")
    elif now - asked[0] >= contention.LOOP_YIELD_S and not asked[1]:
        flag.write_text(f"{pid} {asked[0]} cut", encoding="utf-8")
        cuts.cut("loop_yield_wait", "the deploy stopped waiting for the discover loop to yield at a checkpoint and stops it", dropped=1)
        said.append(f"discover loop {pid} did not yield in {contention.LOOP_YIELD_S:.0f} s; the deploy stops it")
    # Asked each turn: an eval the loop starts before its checkpoint is asked too.
    for p in [pid, *evals(pid)]:
        try:
            os.kill(p, sig)
        except OSError as exc:
            said.append(f"discover loop {pid}: {p} not asked to yield: {exc}")
    return said


def _settle_alerted() -> Path:
    from harness import workqueue as wq
    return wq.root() / "deploy-settle-alerted"


def settle_deploys(alert=None) -> list | None:
    """deploy.settle, logged rather than raised; None when it failed, alerted once per distinct failure. #1506, #1783."""
    import sqlite3

    from harness import deploy
    try:
        got = deploy.settle()
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        said = f"deploy settle failed, so no deploy moves until it reads: {type(exc).__name__}: {exc}"[:500]
        print(f"{time.strftime('%H:%M:%S')} {said}", flush=True)
        try:
            before = _settle_alerted().read_text(encoding="utf-8")
        except OSError:
            before = ""
        if before != said:
            _settle_alerted().write_text(said, encoding="utf-8")
            (alert or deploy._alert_here)(said)
        return None
    _settle_alerted().unlink(missing_ok=True)
    for d in got:
        print(f"{time.strftime('%H:%M:%S')} settled {d}", flush=True)
    return got


def lift_settled_deploy(now: float | None = None) -> str:
    """Lift a pause that names a deploy whose record has settled: nothing is left to lift it. A gone pid with no outcome stays for needs-you. #2496."""
    from harness import deploy
    got = body()
    mark = queue_hold.deploy_hold(got) if got else None
    if not mark or mark.get("id") is None:
        return ""
    act = deploy.activity(time.time() if now is None else now, mark["id"])
    if act is None or act["running"] or act["finished_at"] is None:
        return ""
    if body() != got:
        return ""
    resume()
    said = f"queue pause lifted: deploy {mark['id']} settled and left it behind ({got.splitlines()[0]})"
    print(f"{time.strftime('%H:%M:%S')} {said}", flush=True)
    return said


def watch_deploys(now: float | None = None) -> dict | None:
    """deploy.watch_wait, logged rather than raised: a pending deploy waiting too long alerts once. #1672."""
    from harness import deploy
    try:
        got = deploy.watch_wait(now)
    except Exception as exc:  # noqa: BLE001 - a check of the wait must not stop the worker, on any store
        print(f"{time.strftime('%H:%M:%S')} deploy wait check failed: {exc}", flush=True)
        return None
    if got is not None:
        print(f"{time.strftime('%H:%M:%S')} alerted: {deploy.wait_line(got)}", flush=True)
    return got


def preempt_turn(now: float) -> None:
    """The scheduler's yield requests, each guarded so none stops the worker: measurement pauses for a due deploy, batch work for a client's waiting job. #1672, #2339, #2455."""
    try:
        said = preempt_for_deploy(now)
    except Exception as exc:  # noqa: BLE001 - preempting must not stop the worker, on any store
        said = [f"preempting for the deploy failed: {exc}"]
    try:
        said += preempt_for_serving(now)
    except Exception as exc:  # noqa: BLE001 - yielding to a client must not stop the worker, on any store
        said += [f"yielding to a client's waiting job failed: {exc}"]
    for line in said:
        print(f"{time.strftime('%H:%M:%S')} {line}", flush=True)


def upkeep(now: float) -> None:
    """Each worker turn, no scheduling: a deploy waiting too long alerts once (#1672), a stale pause lifts, a dead gateway switch settles (#1899)."""
    from harness import gateway_switch
    watch_deploys(now)
    try:
        lift_settled_deploy(now)
    except Exception as exc:  # noqa: BLE001 - lifting a stale pause must not stop the worker
        print(f"{time.strftime('%H:%M:%S')} stale deploy pause check failed: {exc}", flush=True)
    try:
        from harness import monitor
        monitor.disk_held(now)
    except Exception as exc:  # noqa: BLE001 - a disk re-alert must not stop the worker
        print(f"{time.strftime('%H:%M:%S')} disk pause check failed: {exc}", flush=True)
    gateway_switch.turn()


def _claim_flag() -> Path:
    from harness import workqueue as wq
    return wq.root() / "deploy-claim"


def _claimed_at(me: int, now: float) -> float:
    """When this deploy first held the head of the queue with another job still on the machine; written once."""
    try:
        who, at = _claim_flag().read_text(encoding="utf-8").split()
        got = float(at) if who == str(me) else None
    except (OSError, ValueError):
        got = None
    if got is None:
        _claim_flag().write_text(f"{me} {now}", encoding="utf-8")
    return now if got is None else got


def _holders(job: dict, live: dict) -> list[dict]:
    """The jobs but `job` that still hold this machine: a live thread of this worker, or a running job with a process or a claim not yet started. #1795, #1895."""
    from harness import workqueue as wq
    me = wq._key(job["id"])
    ids = {wq._key(i) for _, i in live.values()}
    with wq._store() as c:
        ids |= {wq._key(j["id"]) for j in wq.running_here(c) if job_procs._pid_of(j["id"]) is not None or job_claim.starting(j["id"])}
    ids.discard(me)
    return [j for i in sorted(ids, key=lambda k: (k is None, k)) if i is not None and (j := wq.get(i)) is not None]


def claim_for_deploy(job: dict, live: dict, now: float, alert=None) -> bool:
    """A deploy first in the queue's order takes the whole machine, and this is the only place that waits for it to be free. #2455.

    Batch jobs running here are sent the stop to resume after it and never held for, even one that ignores it (#2322, RULE #1476); a job a client waits on holds it until it ends. Past
    deploy_quiesce_timeout the deploy fails not quiesced with the store untouched (#1795). True once no client's job holds the machine.
    """
    from harness import contention, cuts, deploy, workqueue as wq
    holders = _holders(job, live)
    batch = {j["id"] for j in holders if contention.batch(j)}
    said = stop_running(only=batch) if batch else []
    holders = [j for j in holders if j["id"] not in batch]
    if not holders:
        _claim_flag().unlink(missing_ok=True)
        for line in said:
            print(f"{time.strftime('%H:%M:%S')} {line}", flush=True)
        return True
    since = _claimed_at(wq._key(job["id"]), now)
    if now - since >= deploy.QUIESCE_TIMEOUT_S:
        who = ", ".join(wq.label(j["id"]) for j in holders)
        why = f"{deploy.NOT_QUIESCED}: job {who} still running here after {deploy.QUIESCE_TIMEOUT_S:.0f} s; the store is untouched"
        with wq._store() as c:
            moved = js.move(c, job["id"], js.PENDING, js.FAILED, js.NOT_QUIESCED, why, finished_at=now)
            c.commit()
        if moved:
            cuts.cut("harness/deploy.py:QUIESCE_TIMEOUT_S", "deploy quiesce", kept=0, dropped=1)
            _claim_flag().unlink(missing_ok=True)
            (alert or deploy._alert_here)(f"deploy of {str(job.get('output') or '')[:12]} failed before the switch: {why}")
            said.append(why)
    for line in said:
        print(f"{time.strftime('%H:%M:%S')} {line}", flush=True)
    return False
