"""`soh battery`: pi agent battery: fixture tasks run by pi on each agent model, graded by outside checks (#soh-os1.57)."""
from __future__ import annotations

import subprocess
from pathlib import Path

from harness import battery, paths
from harness.commands.common import emit

runner = subprocess.run


def add_parser(sub) -> None:
    p = sub.add_parser("battery", help="pi agent battery: fixture tasks run by pi on each agent model, graded by outside checks")
    sp = p.add_subparsers(dest="battery_cmd", required=True)
    r = sp.add_parser("run", help="run the tasks on one model, k times each")
    r.add_argument("--model", required=True)
    r.add_argument("--task")
    r.add_argument("--k", type=int, default=battery.K)
    r.add_argument("--root", type=Path, default=paths.REPO / "evals" / "agent_battery")
    r.set_defaults(func=cmd_battery)
    rep = sp.add_parser("report", help="summarize every results.jsonl under a directory")
    rep.add_argument("dir", type=Path)
    rep.set_defaults(func=cmd_report)


def cmd_battery(a) -> int:
    raise NotImplementedError


def cmd_report(a) -> int:
    raise NotImplementedError
