"""`soh serving`: per-lane uptime over 1 h, 24 h and 7 d from the probe's rows, with the last failure and its reason (#2320)."""
from __future__ import annotations

import time
from pathlib import Path

from harness import serving_probe
from harness.commands.common import emit, note


def add_parser(sub) -> None:
    p = sub.add_parser("serving", help="per-lane uptime of what the second machine's probe calls through MCP, over 1 h, 24 h and 7 d")
    p.add_argument("--rows", default="", help="the probe's rows file (default: the one the probe ships to this machine)")
    p.set_defaults(func=cmd_serving)


def cmd_serving(a) -> int:
    path = Path(a.rows) if a.rows else serving_probe.shipped_path()
    now = time.time()
    rows = serving_probe.load(path)
    if not rows:
        note(f"no probe rows in {path}: the probe has not run, or has not shipped here")
    rep = serving_probe.report(rows, now)
    for ln in serving_probe.lines(rep, now):
        note(ln)
    emit(lanes=rep)
    return 0
