"""`soh holdout-sources`: Holdout case sources for a closed lane: screened offline on licence, contamination, saturation and discrimination; the owner approves each by PR (#2249)."""
from __future__ import annotations

from harness.commands.common import emit, lent_store, note


def add_parser(sub) -> None:
    p = sub.add_parser("holdout-sources", help="Holdout case sources for a closed lane: screened offline on licence, contamination, saturation and discrimination; the owner approves each by PR")
    p.add_argument("--lane", action="append", default=None, help="only this closed lane (repeatable)")
    p.add_argument("--night", action="store_true", help="queue the night sample as one GPU job (what the night unit runs)")
    p.add_argument("--sample", action="store_true", help="draw the sample now: rows of each pending source through the incumbent and the lane's weaker reference")
    p.add_argument("--draft-pr", metavar="SOURCE", help="queue an agent that builds the draft importer PR of a proposed source; it never merges")
    p.add_argument("--draft-run", metavar="SOURCE", help="run that agent now (the queued job's command)")
    p.set_defaults(func=cmd_holdout_sources)


def cmd_holdout_sources(a) -> int:
    from harness import holdout_sample, holdout_sources
    if a.night:
        import sys

        from harness import hold, resources
        held = hold.held()
        if held:
            note(f"holdout sample: not queued, {held}")
            emit(job=None, held=True)
            return 0
        job = holdout_sample.queue_once([sys.executable, "-m", "harness.cli", "holdout-sources", "--sample"],
                                        "holdout sources night sample", resources.GPU)
        note(f"holdout sample: job {job['id']}{' already queued' if job.get('existed') else ' queued'}")
        emit(job=job["id"], existed=bool(job.get("existed")))
        return 0
    if a.sample:
        from harness import memory_store as ms
        conn = ms.connect()
        try:
            got = holdout_sample.night(conn)
        finally:
            conn.close()
        note(f"holdout sample: {len(got['sampled'])} sampled, {len(got['proposed'])} proposed" + (f"; stopped: {got['stopped']}" if got["stopped"] else ""))
        emit(**got)
        return 0
    if a.draft_pr:
        job = holdout_sample.draft_job(a.draft_pr)
        note(f"holdout importer PR: job {job['id']}{' already queued' if job.get('existed') else ' queued'}")
        emit(job=job["id"], existed=bool(job.get("existed")))
        return 0
    if a.draft_run:
        got = holdout_sample.draft_pr(a.draft_run)
        note(f"holdout importer PR: agent exited {got['rc']} in {got['worktree']}")
        emit(**got)
        return got["rc"]
    with lent_store() as conn:
        got = holdout_sources.propose(conn, a.lane)
    for lane, g in got.items():
        note(holdout_sources.line(lane, g))
        for r in g["sources"]:
            note(f"  {r['state']}: {r['source']}: " + "; ".join(f"{k} {v['status']}" for k, v in r["screens"].items()))
            if r.get("draft"):
                note("  needs you: " + r["draft"]["line"])
    emit(lanes=got)
    return 0
