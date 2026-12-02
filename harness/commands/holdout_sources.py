"""`soh holdout-sources`: Holdout case sources for a closed lane: screened offline on licence, contamination, saturation and discrimination; the owner approves each by PR (#2249)."""
from __future__ import annotations

from harness.commands.common import emit, lent_store, note


def add_parser(sub) -> None:
    p = sub.add_parser("holdout-sources", help="Holdout case sources for a closed lane: screened offline on licence, contamination, saturation and discrimination; the owner approves each by PR")
    p.add_argument("--lane", action="append", default=None, help="only this closed lane (repeatable)")
    p.set_defaults(func=cmd_holdout_sources)


def cmd_holdout_sources(a) -> int:
    from harness import holdout_sources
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
