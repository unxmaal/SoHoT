"""`soh battery`: pi agent battery: fixture tasks run by pi on each agent model, graded by outside checks (#soh-os1.57)."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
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
    tasks = battery.load_tasks(a.root)
    if a.task:
        tasks = [t for t in tasks if t.id == a.task]
    if not tasks:
        print(f"no battery task {a.task!r} under {a.root}" if a.task else f"no battery tasks under {a.root}")
        return 2
    out = paths.home() / "out" / "battery" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for task in tasks:
        for i in range(a.k):
            r = battery.run_one(task, a.model, i, out, run=runner)
            print(f"{task.id} run {i}: {'ok' if r.ok else 'FAIL'} {r.detail}")
    print(out)
    emit(out=str(out))
    return 0


def cmd_report(a) -> int:
    results = []
    for f in sorted(a.dir.rglob("results.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                results.append(battery.Result(**{**d, "pi": battery.PiRun(**d["pi"])}))
    print("model  tasks  passed  adequate")
    for row in battery.summarize(results):
        print(f"{row['model']}  {row['tasks']}  {row['passed']}  {'yes' if row['adequate'] else 'no'}")
    return 0
