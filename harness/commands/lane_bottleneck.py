"""`soh lane-bottleneck`: Per-lane bottleneck report: the constraint that stops each lane, how much it affects and what relieves it (#2248)."""
from __future__ import annotations

from harness.commands.common import emit, lent_store, note


def add_parser(sub) -> None:
    p = sub.add_parser("lane-bottleneck", help="Per-lane bottleneck report: the constraint that stops each lane, how much it affects and what relieves it")
    p.set_defaults(func=cmd_lane_bottleneck)


def cmd_lane_bottleneck(a) -> int:
    from harness import lane_bottleneck
    with lent_store() as conn:
        got = lane_bottleneck.report(conn)
    for r in got["lanes"]:
        note(lane_bottleneck.line(r))
    emit(**got)
    return 0
