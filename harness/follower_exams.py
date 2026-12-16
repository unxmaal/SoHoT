"""The exam job a code win held for its followers' holdouts runs, then judges the win again (#2472)."""
from __future__ import annotations


def queue(store, vid: int) -> None:
    """A code win held for its followers' holdouts queues them behind the contention gate."""
    from harness import adopt
    for job in adopt.queue_follower_exams(store, vid):
        print(f"    follower holdout queued behind the contention gate as job {job['id']}: {job['title']}", flush=True)


def run(vid: int, lane: str) -> int:
    """`soh adopt --follower-exam VID --lane L`: sit the follower lane's holdout for a held code win, then adopt or decline it."""
    from harness import adopt, runner_gaps, screen
    from harness import memory_store as ms
    from harness.commands import measure
    from harness.commands.common import err
    store = ms.connect()
    try:
        held = adopt._held_for(store, vid)
        if held is None or lane not in held[1]["lanes"]:
            print(f"  verdict {vid} is not held for the {lane} holdout any more, so there is nothing to run", flush=True)
            return 0
        inc_spec, spec = held[1]["incumbent"], held[1]["challenger"]
        if not adopt._follower_check(store, lane, inc_spec, spec)[1]:
            print(f"  {lane}: both have sat the holdout already", flush=True)
            adopt.settle_follower_hold(store, vid)
            return 0
    finally:
        store.close()
    argv = [*runner_gaps.launcher([inc_spec, spec], ["uv", "run", "python"], lane), "-m", "evals.run", "--modality", lane,
            "--split", "holdout", "--candidates", f"{inc_spec},{spec}", *measure._pinned_arms(inc_spec, spec)]
    route = screen.routed_gateway(spec)
    if route:
        argv += ["--gateway", route]
    print(f"\n  {lane}: holdout for {spec} over {inc_spec} (code verdict {vid})\n    {' '.join(argv)}", flush=True)
    proc = measure._launch(argv)
    if proc.returncode != 0:
        return err(proc.stderr.strip()[-400:] or f"the {lane} holdout exited {proc.returncode}")
    store = ms.connect()
    try:
        new = adopt.settle_follower_hold(store, vid)
    finally:
        store.close()
    print(f"    verdict {vid} judged again as verdict {new}" if new else f"    verdict {vid} still waits on another follower holdout", flush=True)
    return 0
