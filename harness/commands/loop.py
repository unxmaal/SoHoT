"""`soh discover --loop`: the tiers chained, the queue they share, and the spend that settles them."""
from __future__ import annotations

from evals import watch
from harness import incumbent_down, lanes, methods, nonmodel_share, repo_gate
from harness.commands import discover as discover_cmd
from harness.commands import measure as measure_cmd
from harness.commands import screen as screen_cmd


def _queueable(store, want: str = "", scored: bool = False) -> tuple[list[dict], int]:
    """The waiting candidates in scope, and how many there are.

    SCOPE FIRST, THEN LIMIT. cmd_queue used to fetch `top * 4` rows and filter
    those, so `--lane` did not scope the queue: it sampled the backlog in
    whatever order the store returned it and kept whatever matched. At the
    default --top 25 the sample is 100 of 114 and the defect is invisible; at
    --top 2 it is 8, and the image lane reported empty while holding five
    candidates. A narrow budget is exactly when the scope matters most, and it
    was where the sampling bit hardest. Issue #209.

    The returned count is the in-scope total, because a scoped queue printing
    "5 of 114 waiting" answers a different question with its denominator than
    with its numerator.
    """
    from harness import rank
    from harness import memory_store as ms

    rows = ms.judgeable(store, limit=1_000_000, limit_knob="harness/commands/loop.py:_queueable->ms.judgeable(limit)",
                        **({"scored": True} if scored else {}))
    if want:
        rows = [r for r in rows if methods.serves(r["name"], rank.lane_of(r), want)]
    return rows, len(rows)


#: The loop, in order: (label, the attribute cmd_discover dispatches on, does
#: it need --run). Sweeping reads feeds and the GitHub API and takes about a
#: minute, which is the "find what exists" step and runs either way. INSPECT
#: CLONES SOURCE, measured at over ten minutes across a full queue, so it is
#: gated with the rest: a dry run that takes ten minutes is not a dry run.
LOOP_STEPS = (("sweep", "sweep", False),
              ("inspect", "inspect", True),
              ("queue", "queue", False))

#: How many queued candidates the loop's inspect step sizes, which is NOT
#: `--top`. Those are two different questions and tying them together is what
#: made the loop inert: `--top` is how many candidates to carry the whole way
#: and spend disk on, so `--top 1` is a sensible thing to ask for, while
#: inspecting one row of a 46-row queue leaves the other 45 unsized and the
#: fetch tier refuses every one of them. Inspection downloads nothing.
LOOP_INSPECT = 50

#: The spend's steps, after LOOP_STEPS, for the heartbeat's step N of M. #251.
SPEND_STEPS = ("retests", "reverify", "knob sweeps", "disk", "screen", "measure")
LOOP_TOTAL = len(LOOP_STEPS) + len(SPEND_STEPS)


#: A sweep that stopped because the weights volume went away exits as a paused eval does. #1481.
PAUSED = watch.PAUSED


class WeightsGone(Exception):
    """The weights volume went away between steps: the sweep pauses before `tier`. #1481."""

    def __init__(self, tier: str, reason: str):
        super().__init__(reason)
        self.tier, self.reason = tier, reason


#: Exit status of a sweep that yielded to a due deploy; serve-discover.sh goes on from the deployed release. #1675.
YIELDED = 78
#: Seconds between looks at the queue while a yielded sweep waits for the deploy to finish. #1675.
YIELD_POLL_S = 30.0
#: Where a yielded sweep leaves the seconds of its ceiling still unspent, for the sweep that goes on. #1675.
YIELD_FILE = "sweep-yield.json"
#: Set by SIGUSR1: a due deploy asked this sweep to yield at its next checkpoint. #1675.
_ASKED: list = []


class DeployDue(Exception):
    """A due deploy asked the sweep to yield; it stops before `tier` with its measurements paused. #1675."""

    def __init__(self, tier: str):
        super().__init__(f"a due deploy asked the sweep to yield before {tier}")
        self.tier, self.left = tier, None


def _yield_point(tier: str) -> None:
    if _ASKED:
        raise DeployDue(tier)


def _beat(tier: str, **kw) -> None:
    from harness import env, heartbeat
    vol = env.unmounted(env.configured())
    if vol:
        raise WeightsGone(tier, f"the weights volume {vol} {env.NOT_MOUNTED}")
    _yield_point(tier)
    names = [label for label, _, _ in LOOP_STEPS] + list(SPEND_STEPS)
    heartbeat.beat(tier, step=names.index(tier) + 1, **kw)


def _in_fetch_order(store, work_items):
    """Reorder inspect's work to match the order the fetch tier will read.

    Returns the same items, never fewer: a name the fetch queue does not carry
    is still worth inspecting, it simply goes last.
    """
    from harness import fetching
    try:
        ranked = fetching.in_rank_order(
            fetching.queued(store, needs_lane=False), store)
    except Exception:  # noqa: BLE001
        # An ordering is an optimisation. Failing to compute one must not
        # stop the tier that does the actual work.
        return work_items
    place = {r["name"]: i for i, r in enumerate(ranked)}
    return sorted(work_items, key=lambda it: place.get(it[0], len(place)))


def _lanes_wanted_lines(rows, ceiling_gib: float, top: int = 10) -> list[str]:
    """The `lanes wanted` section: laneless models by task, evidence only. #558."""
    from harness import rank
    groups = rank.wanted_groups(rows, ceiling_gib=ceiling_gib)
    if not groups:
        return []
    n = sum(len(g["models"]) for g in groups)
    out = ["\n=== lanes wanted ===",
           f"{n} laneless model(s) in {len(groups)} task group(s). A lane is a "
           f"decision for a person; this orders the evidence and decides nothing.",
           f"  {'task':28} {'models':>6} {'publishers':>10} {'sightings':>9}  "
           f"{'fits':7} measurable"]
    for g in groups[:top]:
        metric = f"yes ({g['metric']})" if g["metric"] else "unknown"
        out.append(f"  {g['task']:28} {len(g['models']):>6} {len(g['publishers']):>10} "
                   f"{g['sightings']:>9}  {g['fits']:7} {metric}")
        out.append(f"      e.g. {', '.join(g['models'][:3])}")
        out.append(f"      used here? would anything on this machine act on "
                   f"a {g['task']} answer?")
    if len(groups) > top:
        out.append(f"  ... and {len(groups) - top} more group(s)")
    return out


def _techniques_wanted_lines(rows, want: str = "", per_lane: int = 5) -> list[str]:
    """The `techniques wanted` section: per lane, the papers and repos naming a method. #576."""
    from harness import rank
    groups = rank.techniques_wanted(rows, want)
    laneless = 0 if want else rank.techniques_laneless(rows)
    if not groups and not laneless:
        return []
    n = sum(len(g["techniques"]) for g in groups)
    out = ["\n=== techniques wanted ===",
           f"{n} technique(s) in {len(groups)} lane(s). Implementing a method is a "
           f"job for a person or an agent; this lists the evidence and decides nothing."]
    for g in groups:
        out.append(f"  {g['lane']}  {len(g['techniques'])} technique(s), "
                   f"{g['sightings']} sighting(s)")
        for t in g["techniques"][:per_lane]:
            out.append(f"    {int(t.get('times') or 0)}x  {t.get('title') or t['name']}")
            if t.get("url"):
                out.append(f"        {t['url']}")
        if len(g["techniques"]) > per_lane:
            out.append(f"    ... and {len(g['techniques']) - per_lane} more")
    if want:
        return out
    from harness import lanes
    unlaned = rank.techniques_unlaned(rows)
    for bucket, why in ((lanes.SERVING, "not a lane: a serving method"),
                        (lanes.GENERAL, "not a lane: a general text-model method")):
        if unlaned[bucket]:
            out.append(f"  {bucket}  {len(unlaned[bucket])} technique(s), {why}")
            out += _technique_titles(unlaned[bucket], per_lane)
    if unlaned[""]:
        out.append(f"  {len(unlaned[''])} technique(s) name no lane the prose routing knows:")
        out += _technique_titles(unlaned[""], per_lane)
    return out


def _technique_titles(rows, per_lane: int) -> list[str]:
    out = [f"    {int(t.get('times') or 0)}x  {t.get('title') or t['name']}" for t in rows[:per_lane]]
    if len(rows) > per_lane:
        out.append(f"    ... and {len(rows) - per_lane} more")
    return out


def _report_loop(a) -> int:
    """The loop under a heartbeat that says where it is, finished however it ends. #251."""
    from harness import heartbeat
    run = bool(getattr(a, "run", False))
    from harness import hold
    held = hold.held() if run else ""
    if held:  # the owner's benchmark hold. #1564
        print(f"=== no sweep: {held} ===", flush=True)
        return 0
    queued = _queued_sweep() if run else ""
    if queued:  # before the heartbeat, which is the queued sweep's. #2111
        print(f"=== no sweep: {queued} ===", flush=True)
        return 0
    heartbeat.start(lane=(getattr(a, "lane", "") or "").strip().lower(),
                    total=LOOP_TOTAL if run else len(LOOP_STEPS))
    restore = _yield_on_signal() if run and _may_yield() else (lambda: None)
    try:
        rc = _run_loop(a)
    except WeightsGone as gone:
        import sys
        heartbeat.pause(gone.tier, gone.reason)
        print(f"\n=== sweep paused before {gone.tier}: {gone.reason} ===", file=sys.stderr, flush=True)
        rc = PAUSED
    except DeployDue as due:
        # Finished before it waits, or the deploy would wait on this sweep's heartbeat.
        heartbeat.pause(due.tier, "yielded to a due deploy; it goes on from the deployed release")
        heartbeat.finish(YIELDED)
        print(f"\n=== sweep yielded to a due deploy before {due.tier} ===", flush=True)
        return _after_deploy(due.left)
    except BaseException as exc:
        heartbeat.finish(None, error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        restore()
    heartbeat.finish(rc)
    return rc


def _queued_sweep() -> str:
    """Why the loop process starts no sweep, else "": one runs as queue jobs, or a broken one is put back in the queue. #2111."""
    from harness import memory_store as ms
    from harness.commands import loop_steps
    conn = ms.connect()
    try:
        for cycle, job in loop_steps.live(conn).items():
            return f"sweep {cycle} runs as queue jobs, its next step job {job}"
        return loop_steps.mend(conn)
    finally:
        conn.close()


def _yield_on_signal():
    """SIGUSR1 asks this sweep to yield at its next checkpoint; the heartbeat says it will. Returns the undo. #1675."""
    import signal

    from harness import heartbeat
    sig = getattr(signal, "SIGUSR1", None)
    _ASKED.clear()
    if sig is None:
        return lambda: None
    try:
        before = signal.signal(sig, lambda *_: _ASKED.append(True))
    except ValueError:  # not the main thread: nothing can ask it, so the heartbeat does not offer
        return lambda: None
    heartbeat.note(heartbeat.YIELDS, True)
    return lambda: signal.signal(sig, before)


def _deploy_in_flight() -> bool:
    """Whether a deploy this sweep yielded to is still pending or switching here. #1675."""
    from harness import paths, queue_pause
    from harness import workqueue as wq
    if queue_pause.deploy_held():
        return False
    try:
        with wq._store() as c:
            return any(j["kind"] == wq.DEPLOY for j in [*wq.pending(c), *wq.running_here(c)])
    except RuntimeError:
        # A store this code cannot read any more was migrated by the deploy; it is done once the release moved.
        return paths.deploy_checkout() in (None, paths.REPO.resolve())


def _morning(now: float) -> float:
    """The first power.SWEEP_MORNING_H local hour after `now`, as an epoch. #2097."""
    import time

    from harness import power
    t = time.localtime(now)
    for day in (t.tm_mday, t.tm_mday + 1):
        at = time.mktime((t.tm_year, t.tm_mon, day, int(power.SWEEP_MORNING_H), 0, 0, 0, 0, -1))
        if at > now:
            return at
    return now


def _after_deploy(left, sleep=None, clock=None, busy=None, held=None) -> int:
    """Wait for the deploy up to power.SWEEP_YIELD_WAIT_S, then hand serve-discover.sh the ceiling it yielded, cut to the morning; 0 if it came first. #1675, #2083, #2097."""
    import json
    import time

    from harness import cuts, paths, power, queue_pause
    sleep, clock, busy = sleep or time.sleep, clock or time.time, busy or _deploy_in_flight
    held = held or queue_pause.deploy_held
    left = float(power.SWEEP_CEILING_H) * 3600 if left is None else float(left)
    end = _morning(clock())
    cap = clock() + float(power.SWEEP_YIELD_WAIT_S)
    stuck = False
    while busy():
        if clock() >= end:
            cuts.cut("sweep_morning_h", "the morning came while the sweep waited for the deploy it yielded to")
            print("=== the morning came while the sweep waited for the deploy; the next sweep goes on ===", flush=True)
            return 0
        if clock() >= cap:
            cuts.cut("sweep_yield_wait", "the sweep stopped waiting for the deploy it yielded to and went on")
            stuck = True
            break
        sleep(YIELD_POLL_S)
    rest = max(0.0, min(left, end - clock()))
    if rest < left:
        cuts.cut("sweep_morning_h", "the morning cut the ceiling a sweep got back after the deploy it yielded to")
    (paths.home() / YIELD_FILE).write_text(json.dumps({"left_s": rest, "at": time.time(), "yields": not stuck}),
                                           encoding="utf-8")
    why = held()
    done = (f"the deploy is not done after {power._hm(power.SWEEP_YIELD_WAIT_S)}; the sweep yields to it no more" if stuck
            else f"the deploy cannot start ({why})" if why else "the deploy is done")
    print(f"=== {done}; the sweep goes on from the deployed release with {power._hm(rest)} "
          f"of its ceiling ===", flush=True)
    return YIELDED


def _may_yield(environ=None) -> bool:
    """False for a sweep going on after it gave up waiting on a deploy, which would only ask it to yield again. #2097."""
    import json
    import os

    from harness import paths
    if (environ if environ is not None else os.environ).get("LH_SWEEP_RESUMED") != "1":
        return True
    try:
        return json.loads((paths.home() / YIELD_FILE).read_text(encoding="utf-8")).get("yields", True) is not False
    except (OSError, ValueError, AttributeError):
        return True


def _ceiling_s(a, environ=None) -> float:
    """The sweep's ceiling; a sweep going on after a deploy it yielded to has only what that one left. #1675."""
    import json
    import os

    from harness import paths, power
    full = float(getattr(a, "ceiling_h", None) or power.SWEEP_CEILING_H) * 3600
    if (environ if environ is not None else os.environ).get("LH_SWEEP_RESUMED") != "1":
        return full
    path = paths.home() / YIELD_FILE
    try:
        got = float(json.loads(path.read_text(encoding="utf-8"))["left_s"])
    except (OSError, ValueError, KeyError, TypeError):
        return full
    path.unlink(missing_ok=True)
    return min(full, max(0.0, got))


#: The store lease one discover loop holds, so machines sharing a store never sweep together. #703.
LEASE = "discover-loop"
#: How long a loop's lease outlives a holder that vanished without releasing it. #703.
LEASE_S = 24 * 3600.0


def _run_loop(a) -> int:
    """The loop under the store lease: a second machine's loop refuses rather than races. #703."""
    import sys

    from harness import lease
    from harness import memory_store as ms
    from harness import job_procs

    if not getattr(a, "run", False):
        # A dry run spends nothing, so it needs no lease and never refuses.
        return _run_loop_held(a)
    conn = ms.connect()
    try:
        who = lease.owner(conn)
        held = lease.take(conn, LEASE, who, LEASE_S, alive=job_procs.alive)
    finally:
        conn.close()
    if held:
        print(f"another discover loop holds the store lease (machine {held.get('machine_id')}, "
              f"pid {held.get('pid')}); not starting a second", file=sys.stderr)
        return 1

    def keep() -> bool:
        conn = ms.connect()
        try:
            return lease.renew(conn, LEASE, who, LEASE_S)
        finally:
            conn.close()

    try:
        return _run_loop_held(a, keep)
    finally:
        conn = ms.connect()
        try:
            lease.release(conn, LEASE, who)
        finally:
            conn.close()


def _run_loop_held(a, keep=None) -> int:
    """Every step from a sweep to an adopted winner. Issue #201.

    SAYS WHAT IT WOULD DO AND STOPS unless --run. Fetching weights and running
    a lane are the two operations that spend gigabytes and minutes, and a loop
    that starts doing either because something ranked well is how a laptop ends
    up unusable overnight.
    """
    from harness import ceiling
    sweep = ceiling.Sweep(_ceiling_s(a))
    try:
        return _run_steps(a, keep, sweep)
    except DeployDue as due:
        due.left = sweep.remaining()
        raise


def _run_steps(a, keep, sweep) -> int:
    import sys

    run = bool(getattr(a, "run", False))
    rc = 0
    failed: list[str] = []
    for label, attr, needs_run in LOOP_STEPS:
        if needs_run and not run:
            print(f"\n=== {label} (skipped; --run) ===")
            continue
        if keep is not None and not keep():
            print(f"the discover loop lost its store lease before {label}; stopping so two "
                  f"machines never sweep together", file=sys.stderr)
            return 1
        print(f"\n=== {label} ===")
        _beat(label)
        if attr == "inspect":
            for repair, args in (*_repairs(a), (_trial_runtimes, ())):
                rc = _repair(label, repair, args, failed) or rc
        rc = _tier(a, label, attr, failed) or rc
    rc = _report(a, failed) or rc
    if not run:
        print("\ninspect, fetch, screen and measure not run. Add --run to "
              "spend the disk and the minutes.")
        return _why_nonzero(rc, failed)
    return _why_nonzero(_spend_and_settle(a, rc, failed, sweep), failed)


def _repairs(a) -> tuple:
    """The store repairs the inspect tier runs before it inspects, in order; the runtime trial follows them. #974."""
    return ((_reopen_stale_too_big, ()), (_reopen_unranked, ()),
            (_reopen_upstream_committed, ()), (_reread_runtime_declines, (a,)),
            (_move_past_screen, ()), (_reopen_revisitable, ()),
            (_reopen_harness_declines, ()), (_settle_harness_repos, ()),
            (_rederive_attachments, ()), (_relane_vision, ()), (_route_unlaned, ()))


def _tier(a, label: str, attr: str, failed: list) -> int:
    """One of LOOP_STEPS through cmd_discover, its exit status noted under label."""
    import argparse as _ap
    flags = {f: f == attr for _, f, _ in LOOP_STEPS}
    # INSPECT WHAT THE SWEEP FOUND, not the crowd: without --from-store the queue stays unsized and fetch skips it.
    extra = {"from_store": True, "top": LOOP_INSPECT} if attr == "inspect" else {}
    sub = _ap.Namespace(**{**vars(a), **flags, **extra, "loop": False, "tier_failures": failed})
    seen = len(failed)
    got = discover_cmd.cmd_discover(sub)
    return got if got and len(failed) > seen else _step(label, got, failed)


def _report(a, failed: list) -> int:
    """The queue tier's report: triage, method crossings, what is wanted, engine trials, binding knobs, adoptions."""
    from harness import adopt, fetching, rank
    from harness import memory_store as ms

    rc = 0
    want = (getattr(a, "lane", "") or "").strip().lower()
    store = ms.connect()
    try:
        for line in _triage_lines(store, want, bool(getattr(a, "run", False))):
            print(line)
        for line in _methods_lines(_cross_methods(store, want)):
            print(line)
        from harness import harness_intake
        for line in harness_intake.lines(harness_intake.intake(store)):
            print(line)
        rows, _ = _queueable(store, want)
        if want:
            print(f"\n(scoped to the {want} lane: {len(rows)} candidate(s))")
        for line in _lanes_wanted_lines(rows, ms.this_machine()["ceiling_gb"]):
            print(line)
        tools = rank.tools_wanted(rows)
        stuck = rank.runnerless(rows)
        named = {r["name"] for r in stuck}
        stuck += [r for r in fetching.format_wanted(store, want) if r["name"] not in named]
        named = {r["name"] for r in stuck}
        stuck += [r for r in ms.runner_waits(store, want) if r["name"] not in named]
        got, trial_rc = _engines_lines(store, tools, stuck, bool(getattr(a, "run", False)), failed)
        rc = trial_rc or rc
        for line in got:
            print(line)
        for line in _techniques_wanted_lines(ms.techniques(store), want):
            print(line)
        _report_binding(store)
        print(f"\n=== adopted ===")
        current = adopt.current(store)
        if current:
            for lane, row in sorted(current.items()):
                print(f"  {lane:8} {row['spec']}  ({row['how']})")
        else:
            print("  nothing adopted yet; every lane serves its typed constant")
    finally:
        store.close()
    return rc


def _step(label: str, got, failed: list) -> int:
    """A step's exit status, with its label noted when it is not 0. #601."""
    if got:
        failed.append(label)
    return got or 0


def _repair(label: str, repair, args, failed: list) -> int:
    """Run one pre-step repair; a crash is a failed step under its label, never the end of the sweep. #974."""
    import traceback
    try:
        repair(*args)
    except Exception as exc:
        traceback.print_exc()
        print(f"  {label}: {repair.__name__} failed ({type(exc).__name__}: {exc}); going on", flush=True)
        return _step(f"{label} ({repair.__name__})", 1, failed)
    return 0


def _why_nonzero(rc: int, failed: list) -> int:
    """Say which steps made the loop exit nonzero, after the publish line hides them. #601."""
    if rc:
        from harness.commands.common import err
        err(f"\nloop exit {rc}: {', '.join(failed) or 'a step'} reported a failure (see above)")
    return rc


def _spend_and_settle(a, rc: int, failed: list | None = None, sweep=None) -> int:
    """_loop_spend, then leave only lane defaults resident in the router. #444."""
    from harness import router
    try:
        rc = _loop_spend(a, rc, failed if failed is not None else [], sweep)
    except Exception as exc:
        if sweep is not None and not sweep.stopped:
            sweep.stopped = f"a {type(exc).__name__} stopped the sweep before its ceiling: {exc}"[:300]
        raise
    finally:
        router.settle("the discovery loop is done")
        if sweep is not None:
            print("\n".join(sweep.summary()))
            from harness import heartbeat
            heartbeat.note(heartbeat.CEILING_UNUSED, sweep.unused())
    _publish_if_enabled()
    return rc


def _publish_if_enabled() -> str:
    """Publish this machine's report when its publish switch is on. #432."""
    from harness import publish
    if not publish.enabled():
        return ""
    print("\n=== publish ===")
    try:
        path = publish.publish_here()
    except Exception as exc:  # noqa: BLE001
        print(f"  not published: {exc}")
        return ""
    print(f"  wrote {path} on the {publish.BRANCH} branch")
    return path


def _loop_spend(a, rc: int, failed: list | None = None, sweep=None) -> int:
    """Screen, measure and adopt, ONE CANDIDATE AT A TIME, each test fetching what it runs (#2015).

    Serial by construction, not by accident. An eval sweeping aliases took this
    machine down by loading a 16 GiB model while a 7.8 GiB one was still
    resident (RULE #193). `--top` is a ceiling on how many candidates it will
    carry the whole way.
    """
    failed = failed if failed is not None else []
    for tier in UPKEEP:
        _upkeep(tier)
    # `--top` is an override; unset, the sweep ceiling sizes the screen and measure. #1084.
    plan = _sized(int(getattr(a, "top", 0) or 0), sweep)
    from harness import case_supply, lane_gate
    with lane_gate.when_closed(case_supply.on_close):
        rc = _screen(a, sweep, plan, failed) or rc
        return _measure(a, sweep, failed, rc)


#: The spend's store upkeep, before the screen.
UPKEEP = SPEND_STEPS[:4]


def _upkeep(tier: str) -> None:
    """One UPKEEP step under its header: retests, reverify, knob sweeps or the disk sweep and the merged worktrees."""
    from harness import disk, worktrees
    print(f"\n=== {tier} ===")
    _beat(tier)
    if tier == "retests":
        _reopen_retests()
        _reopen_missing_in_snapshot()
    elif tier == "reverify":
        _reverify()
        _case_supply()
    elif tier == "knob sweeps":
        _sweeps()
    else:
        disk.sweep()
        worktrees.sweep()


def _screen(a, sweep, plan: dict, failed: list) -> int:
    """The screen step, its share of the sweep ceiling, after one router restart for GGUF files that changed."""
    import argparse as _ap
    import time

    from harness import ceiling, gguf
    top = int(getattr(a, "top", 0) or 0)
    print(f"\n=== screen ===")
    _beat("screen")
    if gguf.pending():
        print("  restarting the router once for the GGUF files the disk sweep removed")
        gguf.relist()
    until = None if top or sweep is None else time.time() + sweep.remaining() * ceiling.SCREEN_FRACTION
    sub = _ap.Namespace(**{**vars(a), "loop": False, "screen": True, "run": True, "json": False,
                           "limit": top or EVERY, "limit_knob": "discover_top",
                           "screen_until": until, "screen_s": plan["per_s"]})
    rc = _step("screen", discover_cmd.cmd_discover(sub), failed)
    # What passed stays on disk for the measure step; queued weights go only for room. #2483.
    _after_verdicts("screen")
    return rc


def _measure(a, sweep, failed: list, rc: int = 0) -> int:
    """The measure step: incumbents first, then each queued measurement that fits the ceiling and memory."""
    from harness import memory_store as ms
    top = int(getattr(a, "top", 0) or 0)
    want = (getattr(a, "lane", "") or "").strip().lower()
    print(f"\n=== measure and adopt ===")
    _beat("measure")
    try:
        measure_cmd.take_incumbents(want)
    except Exception as exc:  # noqa: BLE001 - a lane that cannot take its incumbent keeps the one it has
        print(f"  incumbent from measurement: not checked ({type(exc).__name__}: {exc})", flush=True)
    from harness import screen_window
    store = ms.connect()
    try:
        queued = _queued_lanes(store, want, top)
    finally:
        store.close()
    hold = sweep.remaining() if sweep is not None and queued else 0.0
    done: list[int] = []
    try:
        with screen_window.idle_release(hold, "the measure step", keep=_pinned_incumbents(queued)):
            done.append(_measure_queued(a, sweep, failed, rc, want, top))
            return done[0]
    except screen_window.Refused as exc:
        print(f"  window: {exc}", flush=True)
        # The measure work ran: a restore that failed after it is the window's alert, not this step's failure. #2272.
        return done[0] if done else _step("restore the interactive server's pinned set", 1, failed) or rc


def _queued_lanes(store, want: str, top: int) -> set[str]:
    """The lanes the measure step has measurements queued in. #2087."""
    rows = repo_gate.join(measure_cmd.measurable(store, top or EVERY, want), store, want, on=repo_gate.active())
    return {measure_cmd.lane_for(r, want) for r in rows}


def _pinned_incumbents(lanes) -> set[str]:
    """The pinned stems that answer an incumbent of `lanes`, which a measure window keeps loaded. #2087."""
    from harness import adopt, interactive, screen, winners
    typed, out = winners.typed(), set()
    for lane in lanes:
        incumbent = adopt.default_for(lane, typed.get(lane, ""))
        got = interactive.pinned_here(screen.candidate_for(lane, incumbent) or incumbent) if incumbent else None
        if got:
            out.add(got["stem"])
    return out


def _measure_queued(a, sweep, failed: list, rc: int, want: str, top: int) -> int:
    from harness import backlog_trim, memory_store as ms, queue_value
    store = ms.connect()
    try:
        backlog_trim.record(store)
        queue_value.record(store)
        fresh = measure_queue(store, want, top, sweep)
    finally:
        store.close()
    if not fresh:
        print("  nothing survived the screen, so there is nothing to measure. "
              "A screen that rejects everything is the tier doing its job.")
        if sweep is not None:
            sweep.stopped = "nothing survived the screen to measure"
        return rc
    if sweep is not None:
        sweep.stopped = ""
    paused: list[str] = []
    rc = _measure_all(a, fresh, sweep, failed, rc, paused=paused)
    if sweep is not None and sweep.more:
        # The next job measures the rest on the weights the screen kept. #2111.
        return rc
    # A run paused at an item boundary goes on in this sweep's next item, on the same weights. #1618, #2015.
    _after_verdicts("measure", keep=paused)
    return rc


def _after_verdicts(step: str, **which) -> None:
    """Rejected weights go now, not at the next sweep's disk step; queued ones stay until a verdict or the room is needed. #2011, #2483."""
    from harness import disk
    print(f"\n=== disk after {step} ===")
    disk.sweep(**which)


#: No count cap: the ceiling stops the screen and measure steps. #1084.
EVERY = 1_000_000


def measure_queue(store, want: str, top: int, sweep=None, room=None, slots=None, say=print) -> list[dict]:
    """Paused runs, then the families' order of gain per minute, each gated row's repo comparison just ahead of it. #1323."""
    on = repo_gate.active()
    rows = repo_gate.join(measure_cmd.measurable(store, top or EVERY, want), store, want, on=on)
    gained = _by_gain(store, rows, want, say, gated=(lambda r: repo_gate.needs(store, r, want)) if on else None)
    queue = _by_family(store, gained, sweep, room, slots, say)
    queue = _by_share(store, measure_cmd.resume_first(store, queue, want), want, sweep, say)
    return repo_gate.order(queue, store, want, on=on)


def _by_gain(store, rows: list[dict], want: str, say=print, gated=None) -> list[dict]:
    """Rows by screen posterior, then expected gain per GPU-minute, each key said; ties and unpriced rows keep the survivors order. #1315, #2166."""
    from harness import measure_gain, queue_value
    ordered, gains = measure_gain.order(store, rows, want, gated=gated)
    ordered, gains, dropped = queue_value.floor(ordered, gains)
    queue_value.record_floor(store, dropped)
    for g in dropped:
        say(f"  gain: dropped, {queue_value.BELOW_FLOOR} of {queue_value.MIN_KEY_PER_H:g}/h: {g.line()}")
    for i, g in enumerate(gains):
        say(f"  gain: {i + 1}. {g.line()}")
    return ordered


def _by_family(store, rows: list[dict], sweep, room=None, slots=None, say=print) -> list[dict]:
    """Demoted families after the rest, then the diversity slots at the head; both said and noted for the morning. #1100, #1111."""
    from harness import family, heartbeat
    st = family.standing(store)
    ordered = family.measure_order(rows, st)
    for r in ordered:
        got, said = st.demotion(r, r.get("lane", ""))
        if said:
            say(f"  family: {r.get('name', '')} {'waits behind the rest' if got else 'keeps its place'}: {said}")
    room = room or measure_cmd.room_for

    def fits(row):
        if sweep is not None and sweep.remaining() <= 0:
            return False, "the sweep ceiling is reached"
        ok, _, why = room(row)
        return ok, why

    queue, picks, lines = family.reserve(ordered, st, fits=fits, slots=slots)
    for line in lines:
        say(f"  {line}")
        if sweep is not None:
            sweep.lines.append(line)
    heartbeat.note(heartbeat.DIVERSITY, {"picks": picks, "lines": lines})
    return queue


def _by_share(store, queue: list[dict], want: str, sweep, say=print) -> list[dict]:
    """The non-model rows, paused ones first, take the majority of the measure window at the head; models keep to the rest unless over a cost ceiling. #2511, #2576."""
    from harness import ceiling, measure_gain, model_cost, nonmodel_share, paused, power
    if not queue:
        return queue
    left = sweep.remaining() if sweep is not None else power.SWEEP_CEILING_H * 3600 * (1 - ceiling.SCREEN_FRACTION)
    ctx = measure_gain.context(store)
    rate = model_cost.fetch_bps(store)

    def weigh(row):
        got = measure_gain.score(ctx, row, want)
        return model_cost.weigh_spec(store, row.get("name", ""), got.minutes, got.posterior, rate, got.bounded)
    resumed = {p["proposal"] or p["challenger"] for p in paused.waiting(store)}
    plan = nonmodel_share.reserve(queue, left, lambda r: measure_gain.score(ctx, r, want).minutes, conn=store, weigh=weigh, exempt=resumed)
    for line in plan.lines():
        say(f"  {line}")
        if sweep is not None:
            sweep.lines.append(line)
    return plan.queue


def _sized(top: int, sweep) -> dict:
    """How many screens this sweep has room for, and the seconds one screen is taken to need. #1084."""
    from harness import ceiling, power
    from harness import memory_store as ms
    if top:
        return {"screens": top, "per_s": 0.0, "why": f"--top {top} sets it"}
    store = ms.connect()
    try:
        per = ceiling.screen_s(store)
    finally:
        store.close()
    left = sweep.remaining() if sweep is not None else float(power.SWEEP_CEILING_H) * 3600
    n = ceiling.screens_that_fit(left * ceiling.SCREEN_FRACTION, per)
    return {"screens": n, "per_s": per,
            "why": (f"{n} screen(s) of about {power._hm(per)} fit {ceiling.SCREEN_FRACTION:.0%} "
                    f"of the {power._hm(left)} left of the sweep ceiling")}


def _servable_lanes(rows: list[dict], want: str, sweep, refusal=None) -> list[dict]:
    """The rows whose lane's incumbent the recorded plan serves; each refused lane said once, a harness limit. #1650."""
    refusal = refusal or measure_cmd.lane_refusal
    lanes_of = [measure_cmd.lane_for(r, want) for r in rows]
    why = {lane: refusal(lane) for lane in dict.fromkeys(lanes_of)}
    kept = [r for r, lane in zip(rows, lanes_of) if not why[lane]]
    for lane, line in why.items():
        if line:
            line = f"{line}; {lanes_of.count(lane)} measurement(s) wait"
            print(f"  {line}", flush=True)
            if sweep is not None:
                sweep.lines.append(line)
    return kept


def _measure_all(a, fresh: list[dict], sweep, failed: list, rc: int = 0, room=None, headroom=None,
                 refusal=None, paused: list | None = None) -> int:
    """Each measurement in turn, none while memory is short; after a memory pause, only those that fit now, smallest first. #813, #1082, #1482."""
    room = room or measure_cmd.room_for
    headroom = headroom or measure_cmd.headroom_gb
    queue = _servable_lanes(fresh, getattr(a, "lane", ""), sweep, refusal)
    total, i, tight = len(queue), 0, False
    import time
    split, clock = nonmodel_share.Split(), getattr(sweep, "clock", time.time)
    while queue:
        # A run the deploy paused set sweep.halted; the sweep yields here rather than ending. #1675.
        _yield_point("measure")
        held = _held_back(sweep, len(queue))
        if held:
            sweep.lines.append(held)
            sweep.stopped, sweep.waiting = held, len(queue)
            if not sweep.halted:
                from harness import cuts
                cuts.cut("sweep_ceiling_h", held, value=sweep.ceiling_s / 3600, kept=total - len(queue), dropped=len(queue))
            break
        short = _short_of_room(headroom(), len(queue))
        if short:
            from harness import cuts
            print(f"  {short}", flush=True)
            cuts.cut("min_headroom_gb", short, kept=total - len(queue), dropped=len(queue))
            if sweep is not None:
                sweep.lines.append(short)
                sweep.stopped, sweep.waiting = short, len(queue)
            break
        if tight:
            row, why = _next_fitting(queue, room)
            if row is None:
                line = f"memory: {len(queue)} measurement(s) do not fit now and wait for the next sweep; {why}"
                print(f"  {line}", flush=True)
                sweep.lines.append(line)
                sweep.stopped, sweep.waiting = line, len(queue)
                break
            queue.remove(row)
        else:
            row = queue.pop(0)
        i += 1
        why = _gated(row, getattr(a, "lane", ""))
        if why:
            print(f"  {why}", flush=True)
            continue
        _beat("measure", candidate=row.get("name", ""), item=i, items=total)
        began = clock()
        got = measure_cmd._measure_and_adopt(repo_gate.args_for(a, row), row, sweep)
        split.add(row, clock() - began)
        if got == watch.PAUSED and paused is not None:
            paused.append(row.get("name", ""))
        # A paused pair resumes next sweep; it is not a failed step. #1374.
        tag = incumbent_down.LABEL if got == watch.SILENT else ""
        rc = _step(f"measure {row.get('name', '')}{tag}".strip(), 0 if got == watch.PAUSED else (1 if tag else got), failed) or rc
        if sweep is not None and sweep.stalled:
            # A pause that finished no case is counted like a failed try, so a pair stuck there is not queued for ever. #2394.
            from harness import ceiling
            failed.append(f"measure {sweep.stalled}{ceiling.STALLED}")
            sweep.stalled = ""
        squeezed = sweep is not None and bool(sweep.squeezed)
        if squeezed:
            # Its model is released by now: re-sample memory before each start from here on.
            print(f"  {row.get('name', '')} was paused for memory; going on with what fits, smallest first",
                  flush=True)
            sweep.squeezed, tight = "", True
        if sweep is not None and sweep.pairs_left == 0:
            # A queue job is one comparison, looked at until it decides or pauses; the next job takes the rest. #2111, #2167.
            sweep.more = not squeezed and (bool(queue) or got == watch.PAUSED)
            break
    _say_split(split, sweep, clock())
    return rc


def _say_split(split, sweep, now: float | None = None) -> None:
    """The time this cycle's measurements took by candidate kind, and the night's running total across queue jobs. #2576, #2584."""
    lines = [split.line()]
    if now is not None and split.seconds:
        from harness import memory_store as ms
        from harness import store
        try:
            conn = ms.connect()
            try:
                night, total = nonmodel_share.record_night(conn, split, now)
            finally:
                conn.close()
            lines.append(total.line(scope=f"for the night of {night}"))
        except store.Error as exc:
            lines.append(f"measure split for the night not stored: {type(exc).__name__}: {exc}"[:200])
    for line in lines:
        print(f"  {line}", flush=True)
        if sweep is not None:
            sweep.lines.append(line)


def _short_of_room(room: float, waiting: int) -> str:
    """Why no new measurement starts: fits() would budget under memory.MIN_HEADROOM_GB now, else "". #1482."""
    from harness import memory
    if room >= memory.MIN_HEADROOM_GB:
        return ""
    return (f"memory: only {room:.1f} GB is safely available, under the {memory.MIN_HEADROOM_GB:g} GB a new "
            f"measurement needs; {waiting} measurement(s) wait for the next sweep")


def _gated(row: dict, want: str) -> str:
    """Why the repo gate holds `row` back this sweep, else "". #889."""
    from harness import memory_store as ms
    store = ms.connect()
    try:
        return repo_gate.blocked(store, row, want)
    finally:
        store.close()


def _next_fitting(queue: list[dict], room) -> tuple[dict | None, str]:
    """The smallest queued measurement that fits now (unknown sizes last), or None and why the smallest does not."""
    sized = []
    for n, row in enumerate(queue):
        ok, need, why = room(row)
        sized.append((need is None, need or 0.0, n, ok, why, row))
    sized.sort(key=lambda t: t[:3])
    for _, _, _, ok, _, row in sized:
        if ok:
            return row, ""
    return None, f"{sized[0][5].get('name', '')}: {sized[0][4]}" if sized else ""


def _held_back(sweep, waiting: int) -> str:
    """Why the measure step starts nothing more this sweep, else "": the ceiling, or a run paused on request. #813."""
    if sweep is None or not (sweep.remaining() <= 0 or sweep.halted):
        return ""
    stop = "a run was paused on request" if sweep.halted else "ceiling reached"
    return f"{stop}: {waiting} measurement(s) wait for the next sweep"


def _reverify() -> dict:
    """Queue re-runs of served models whose triggers fired; never runs one inline. #480."""
    from harness import reverify
    from harness import memory_store as ms
    from harness.commands import reverify as reverify_cmd
    store = ms.connect()
    try:
        got = reverify.check(store)
    finally:
        store.close()
    reverify_cmd.report(got)
    return got


def _case_supply() -> list[dict]:
    """Top up each lane's holdout from its synthesizer before the screen and measure steps; a failure never stops the sweep. #2482."""
    from harness import case_supply
    from harness import memory_store as ms
    print("  case supply")
    store = ms.connect()
    try:
        done = case_supply.run(store)
    finally:
        store.close()
    for r in done:
        print(f"    {case_supply.line(r)}")
    return done


def _reopen_retests(now: float | None = None) -> list[str]:
    """Reopen screen and measure rejections whose retest is due. #431."""
    from harness import memory_store as ms
    store = ms.connect()
    try:
        names = ms.reopen_due_retests(store, now)
    finally:
        store.close()
    print(f"  reopened {len(names)} rejection(s) for a retest")
    for n in names:
        print(f"    {n}")
    return names


def _reopen_missing_in_snapshot() -> list[str]:
    """Requeue for screen the BROKEN screens a loader failed on a file missing from our own snapshot. #911."""
    from harness import memory_store as ms
    store = ms.connect()
    try:
        names = ms.requeue_missing_in_snapshot(store)
        copies = ms.requeue_incomplete_copies(store)
    finally:
        store.close()
    print(f"  requeued {len(names)} screen(s) that failed on our own snapshot")
    for n in names:
        print(f"    {n}")
    print(f"  refetching {len(copies)} snapshot(s) missing files their runner opens (#1040)")
    for n in copies:
        print(f"    {n}")
    return names + copies


def _reopen_unranked() -> list[str]:
    """Requeue for inspect the weights a parent's ranking retired before #954."""
    from harness import heartbeat, memory_store as ms
    began = heartbeat.clock()
    store = ms.connect()
    try:
        names = ms.requeue_unranked(store)
    finally:
        store.close()
    heartbeat.mark(heartbeat.REOPENED_UNRANKED, began)
    print(f"  requeued {len(names)} weight(s) a parent's ranking had retired")
    for n in names:
        print(f"    {n}")
    return names


def _reopen_upstream_committed(fetch=None, client=None) -> dict:
    """Requeue for inspect the commit_after refusals whose upstream has committed since. #961."""
    from harness import inspect as ins, memory_store as ms
    store = ms.connect()
    ins.PACE.start()
    try:
        got = ms.requeue_upstream_committed(
            store, lambda repo, registry: ins.upstream_commit(repo, registry, fetch=fetch, client=client))
    finally:
        ins.PACE.end()
        store.close()
    print(upstream_line(got))
    for r in got["committed"]:
        print(f"    {r['name']}  ({r['until']}, last commit {r['last_commit']})")
    return got


def _move_past_screen() -> list[str]:
    """Move to the measure queue the cases/limit declines past their screen that an older requeue reopened to inspect. #1060."""
    from harness import heartbeat, memory_store as ms
    began = heartbeat.clock()
    store = ms.connect()
    try:
        moved = ms.requeue_reopened_too_far(store)
    finally:
        store.close()
    heartbeat.mark(heartbeat.MOVED_PAST_SCREEN, began)
    print(f"  moved {len(moved)} past-screen reopen(s) from inspect to the measure queue")
    for n in moved:
        print(f"    {n}")
    return moved


def _reopen_revisitable() -> list[dict]:
    """Reopen, to the tier each until gates, the refusals whose until this machine now meets, after the runner-gap rewrite. #1055, #1060."""
    from harness import heartbeat, memory_store as ms
    began = heartbeat.clock()
    store = ms.connect()
    try:
        counts = ms.case_counts(store)
        rows = ms.revisitable(store)
        ms.requeue_revisitable(store, rows=rows)
        spent = ms.revisitable(store, spent=True)
    finally:
        store.close()
    heartbeat.note(heartbeat.REVISIT_CASES, counts)
    heartbeat.note(heartbeat.REVISIT_MET, sorted(r["verdict_id"] for r in rows))
    heartbeat.mark(heartbeat.REOPENED_REVISITABLE, began)
    print(f"  requeued {len(rows)} refusal(s) whose until is met here")
    for r in rows:
        outcome, tier = ms.reopens_to(r["until"], r["tier"])
        print(f"    {r['name']}  ({r['until']}) -> {outcome} at {tier}")
    if spent:
        print(f"  left {len(spent)} met until(s) already spent on a reopen that was declined again")
        for r in spent:
            print(f"    {r['name']}  ({r['until']})")
    return rows


def _reopen_harness_declines() -> list[dict]:
    """Reopen the declines of a harness's crossings that a reopen entry in harnesses.yaml says its own fault made wrong. #2587."""
    from harness import harness_intake, memory_store as ms
    store = ms.connect()
    try:
        got = harness_intake.reopen(store)
    finally:
        store.close()
    print(f"  reopened {len(got)} harness decline(s) a declaration's reopen entry names")
    for r in got:
        print(f"    {r['name']}  (verdict {r['verdict_id']}: {r['why']})")
    return got


def _settle_harness_repos() -> list:
    """Answer the source repos and harness proposals waiting on a declaration: link a declared one, draft or decline the rest. #2587."""
    from harness import harness_intake, memory_store as ms, rank
    store = ms.connect()
    try:
        keep = {r["name"] for r in rank.tools_wanted(_queueable(store)[0])}
        rows = [r for r in harness_intake.intake(store) if r.declared] + harness_intake.settle_undeclared(store, keep=keep)
    finally:
        store.close()
    for line in harness_intake.lines(rows):
        print(line)
    return rows


def upstream_line(got: dict, requeued: bool = True) -> str:
    """How many commit_after refusals were asked about, answered and reopened. #961."""
    left = got["waiting"] - got["asked"]
    return (f"  asked {got['asked']} of {got['waiting']} commit_after refusal(s) for their upstream's "
            f"last commit: {got['answered']} answered, {len(got['committed'])} committed since"
            + (" and requeued" if requeued else "")
            + (f"; {left} not asked (registry rate-limited)" if left else ""))


def _rederive_attachments() -> dict:
    """Re-read the cards whose attachment an older rule set; every one, the first time. #949."""
    from harness import heartbeat, memory_store as ms
    every = not heartbeat.marked(heartbeat.REDERIVED_ATTACHMENTS)
    began = heartbeat.clock()
    store = ms.connect()
    try:
        got = ms.rederive_attachments(store, every=every)
    finally:
        store.close()
    if every and not got["unread"]:
        heartbeat.mark(heartbeat.REDERIVED_ATTACHMENTS, began)
    print(f"  re-read {got['read']} attachment card(s): {len(got['changed'])} changed, "
          f"{len(got['requeued'])} requeued, {len(got['unread'])} unread, {len(got['gone'])} gone")
    for c in got["changed"]:
        print(f"    {c['name']}: {c['was']} -> {c['now'] or '(a model)'}")
    return got


def _relane_vision() -> list[dict]:
    """Code-lane image-text-to-text rows the text runner cannot load go to the vision lane. #1282."""
    from harness import memory_store as ms
    store = ms.connect()
    try:
        moved = ms.relane_to_vision(store)
        store.commit()
    finally:
        store.close()
    if moved:
        print(f"  moved {len(moved)} image-text-to-text row(s) from code to vision")
    for m in moved:
        print(f"    {m['name']}: by {m['source']}, was {m['state']}")
    return moved


def _route_unlaned() -> list[dict]:
    """Queued rows no lane names get a lane or a recorded reason none applies. #2254."""
    from harness import memory_store as ms, unlaned
    store = ms.connect()
    try:
        moved = unlaned.apply(store)
        store.commit()
    finally:
        store.close()
    if moved:
        print(f"  routed {len(moved)} queued row(s) no lane named")
    for m in moved:
        print(f"    {m['name']}: {m['lane'] or m['source']}")
    return moved


def _reopen_stale_too_big() -> list[str]:
    """Requeue for inspect the too-big refusals judged against a smaller ceiling than this machine's. #880."""
    from harness import heartbeat, memory_store as ms
    began = heartbeat.clock()
    store = ms.connect()
    try:
        names = ms.requeue_stale_too_big(store)
        sized = ms.requeue_old_sizing(store)
    finally:
        store.close()
    heartbeat.mark(heartbeat.REOPENED_TOO_BIG, began)
    heartbeat.mark(heartbeat.REQUEUED_OLD_SIZING, began)
    print(f"  requeued {len(names)} too-big refusal(s) judged against a smaller ceiling")
    for n in names:
        print(f"    {n}")
    print(f"  requeued {len(sized)} refusal(s) sized by the repo total or the library tag (#947)")
    for n in sized:
        print(f"    {n}")
    return names + sized


#: How many runtime declines one loop re-reads the cards of; the rest wait for the next. #950.
REREAD_PER_LOOP = 25


def _reread_runtime_declines(a) -> list[str]:
    """Re-read the cards of screen runtime declines that predate model_type, then rewrite every runtime until by its cause. #950."""
    from harness import heartbeat, memory_store as ms
    from harness.commands import common
    began = heartbeat.clock()
    store = ms.connect()
    try:
        from harness import cuts
        names = cuts.take(ms.cards_to_reread(store), REREAD_PER_LOOP, "screen_reread_per_loop",
                          "runtime decline cards left for the next loop", conn=store)
    finally:
        store.close()
    if names:
        print(f"  re-reading {len(names)} runtime decline card(s) for their model type")
        discover_cmd._report_inspect(common.parsed(
            "discover", "--inspect", repos=names, budget=getattr(a, "budget", 900), top=len(names)))
    store = ms.connect()
    try:
        moved = ms.rewrite_runner_gap_untils(store)
        store.commit()
    finally:
        store.close()
    heartbeat.mark(heartbeat.REWROTE_RUNNER_GAPS, began)
    print(f"  {len(moved)} runtime decline(s) now wait on their cause")
    for n in moved:
        print(f"    {n}")
    return moved


def _trial_runtimes() -> list[dict]:
    """Propose each pinned runtime's newer release, trial the next one sandboxed, and print every verdict. #1474."""
    from harness import memory_store as ms, runtime_trials
    store = ms.connect()
    try:
        watched = runtime_trials.watch(store)
        tried = runtime_trials.trial(store)
    finally:
        store.close()
    print("\n".join(runtime_trials.lines(watched, tried)))
    return tried


def _cross_methods(store, want: str = "") -> list[tuple[str, str, bool]]:
    """Queue each registered method over each lane's incumbent; (lane, spec, newly queued). #576.
    A known crossing is left alone. Interim until proposals carry a category: kind `method`."""
    from harness import adopt, methods, reasons, winners
    from harness import memory_store as ms
    typed = winners.typed()

    def incumbent_of(lane):
        return adopt.default_for(lane, typed.get(lane, ""), conn=store)

    out = []
    for lane in lanes.ALL:
        if (want and lane != lanes.canonical(want)) or lanes.is_closed(lane):
            continue
        for spec in methods.crossings(lane, incumbent_of):
            known = store.execute("SELECT 1 FROM proposals WHERE name = ?",
                                  (spec,)).fetchone()
            if not known:
                parsed = methods.parse(spec)
                ms.record(store, ms.Seen(
                    name=spec, source=methods.CROSSING_SOURCE, kind=methods.CROSSING_KIND,
                    lane=lane, resolved=spec,
                    why=f"{parsed.method.name} over the incumbent {parsed.base}",
                    description=parsed.method.note))
                ms.decide(store, spec, "queued", tier=ms.INSPECT,
                          detail=f"a registered method over the {lane} lane's incumbent",
                          reason=reasons.CANDIDATE)
            out.append((lane, spec, not known))
    return out


def _triage_lines(store, want: str = "", run: bool = False) -> list[str]:
    """Technique proposals into method crossings before the loop crosses its registered methods; drafts only with --run. #993."""
    from harness import technique_triage as tt
    got = tt.triage(store, want=lanes.canonical(want) if want else "") if run else None
    return tt.lines(store, got)


def _engines_lines(store, tools: list, stuck: list, run: bool = False,
                   failed: list | None = None) -> tuple[list[str], int]:
    """Engines and runners wanted, trialed with --run; a crashed trial pass is a failed step, never the end of the sweep. #1475."""
    import traceback
    from harness import engine_trials as et
    got, rc = None, 0
    if run and (tools or stuck):
        try:
            got = et.sweep(store, tools, stuck)
        except Exception as exc:
            traceback.print_exc()
            print(f"  engine trials failed ({type(exc).__name__}: {exc}); going on", flush=True)
            rc = _step("engine trials", 1, failed if failed is not None else [])
    return et.lines(store, tools, stuck, got), rc


def _methods_lines(crossed) -> list[str]:
    """The `methods` section: which crossings were queued this run and which were known."""
    if not crossed:
        return []
    out = ["\n=== methods ===",
           "each registered method over each lane's incumbent, queued like any candidate:"]
    for lane, spec, new in crossed:
        out.append(f"  {'queued' if new else 'known ':6}  {lane:8} {spec}")
    return out


def _report_binding(store, now: float | None = None) -> None:
    """The knobs whose limits this machine's recent runs keep hitting. #636."""
    from harness import binding, cuts, runs
    cuts.flush(store)
    print("\n=== binding knobs ===")
    print(binding.render(binding.count(store, now=now, machines=runs.here(store))))


def _sweeps() -> dict:
    """Settle finished knob sweeps and queue one per binding knob not yet swept here. #636."""
    from harness import memory_store as ms, sweeps
    store = ms.connect()
    try:
        got = sweeps.check(store)
    finally:
        store.close()
    print(sweeps.render(got))
    return got
