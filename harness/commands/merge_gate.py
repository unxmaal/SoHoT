"""`soh merge-gate`: The local merge gate: test a pull request's head merged onto main in a clean worktree and post the verdict as a commit status (#2110)."""
from __future__ import annotations

from pathlib import Path

from harness.commands.common import emit, err, note


def add_parser(sub) -> None:
    p = sub.add_parser("merge-gate", help="The local merge gate: test a pull request's head merged onto main in a clean worktree and post the verdict as a commit status")
    p.add_argument("--pr", type=int, default=None, help="only this pull request (default: main's tip and every open one)")
    p.add_argument("--main", action="store_true", help="only main's tip, waiting for a pass that holds the lock like --pr does")
    p.add_argument("--repo", default="", help="the checkout whose origin is tested (default: the deploy checkout, else this one)")
    p.add_argument("--wait", type=float, default=None, help="seconds to wait for a pass that holds the lock before giving up (default: the merge_gate_wait knob with --pr, none without)")
    p.add_argument("--foreground", action="store_true", help="with --pr: run the pass in this process, as before, instead of starting one that outlives the call")
    p.add_argument("--stats", action="store_true", help="what the last merged pull requests waited for a verdict, from the local-gate statuses")
    p.add_argument("--last", type=int, default=30, help="with --stats: how many merged pull requests")
    p.add_argument("--first", action="store_true", help="with --pr: put this pull request first in the next order a pass makes, whoever has waited longer; the running pass reads it before its next tree")
    p.add_argument("--again", action="store_true", help="test a tree again though it has its verdict")
    p.add_argument("--queue", action="store_true", help="queue one pass as a cpu job and return, for a button that cannot wait out a suite")
    p.set_defaults(func=cmd_merge_gate)


def cmd_merge_gate(a) -> int:
    from harness import deploy_guard, merge_gate, paths
    repo = Path(a.repo) if a.repo else (paths.deploy_checkout() or paths.REPO)
    if a.queue:
        job = merge_gate.enqueue(repo)
        note(f"queued {job['id']}: {job['title']}" if job else "a merge gate pass already waits or runs")
        emit(job=job)
        return 0
    if a.stats:
        got = merge_gate.stats(lambda argv: deploy_guard._gh(argv, cwd=str(repo)), a.last)
        note("\n".join(f"{k}: {v}" for k, v in got.items()))
        emit(**got)
        return 0
    main = getattr(a, "main", False)
    if main and a.pr is not None:
        return err("merge gate: --main and --pr name different trees; give one")
    if a.first:
        if a.pr is None:
            return err("merge gate: --first needs --pr N")
        row = merge_gate.ask_first(a.pr)
        note(f"#{a.pr} goes first in the next order a pass makes (asked by {row['by']})")
    if a.pr is not None and not a.foreground:
        return _await(repo, a)
    named = main or a.again or a.pr is not None
    try:
        wait = a.wait if a.wait is not None else (merge_gate.WAIT_S if named else 0.0)
        rows = merge_gate.run_pass(repo, only=a.pr, again=a.again, say=note, wait=wait, main_only=main, strict=named)
    except (merge_gate.GateError, merge_gate.LockHeld, deploy_guard.GhError) as exc:
        return err(f"merge gate: {exc}")
    for r in rows:
        who = f"#{r['pr']['number']}" if r["pr"] else "main"
        note(f"{who} {r['head'][:12]} on {r['base'][:12]}: {r['state']} ({r['key'][:17]})"
             + (" (judged by an earlier pass)" if r.get("cached") else f", log {merge_gate.log_path(r['head'])}"))
    if not rows:
        note(f"no verdict for #{a.pr} yet" if a.pr is not None else
             "nothing to test: main's tip has its verdict" if main else "nothing to test: every tree has its verdict")
    emit(rows=rows)
    if a.pr is not None and not rows:
        return 1
    return 1 if any(r["state"] == merge_gate.ERROR for r in rows) else 0


def _row(r: dict) -> str:
    who = f"#{r['pr']['number']}" if r["pr"] else "main"
    return f"{who} {r['head'][:12]} on {r['base'][:12]}: {r['state']} ({r['key'][:17]})"


def _await(repo, a) -> int:
    """Start a pass that outlives this call, then report the verdict on #N; with none inside the wait, its place in the queue. #2263"""
    from harness import deploy_guard, merge_gate
    gh = lambda argv: deploy_guard._gh(argv, cwd=str(repo))  # noqa: E731
    try:
        if merge_gate.start(repo):
            note("started a merge gate pass that keeps running when this call ends")
        row = merge_gate.await_verdict(repo, a.pr, a.wait if a.wait is not None else merge_gate.CALL_WAIT_S, gh, note)
        where = None if row else merge_gate.position(repo, a.pr, gh)
    except (merge_gate.GateError, deploy_guard.GhError) as exc:
        return err(f"merge gate: {exc}")
    if row:
        note(f"{_row(row)} (judged by the pass)")
        emit(rows=[row])
        return 0
    if where is None:
        return err(f"merge gate: #{a.pr} is not an open, non-draft pull request on main from this repository's own branch")
    note(f"#{a.pr} has no verdict yet: {where['ahead']} tree(s) ahead of it, about {int(where['eta_s'] // 60)} min; "
         f"run `soh merge-gate --pr {a.pr}` again to keep waiting")
    emit(rows=[], queue=where)
    return merge_gate.STILL_QUEUED
