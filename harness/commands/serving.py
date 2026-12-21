"""`soh serving`: per-lane uptime over 1 h, 24 h and 7 d from the probe's rows, with the last failure and its reason (#2320), and the daemon fseventsd's recorded memory (#2477)."""
from __future__ import annotations

import time
from pathlib import Path

from harness import disk_clients, lane_served, lanes, serving_hold, serving_probe, workqueue
from harness.commands.common import emit, err, lent_store, note


def add_parser(sub) -> None:
    p = sub.add_parser("serving", help="per-lane uptime of what the second machine's probe calls through MCP, over 1 h, 24 h and 7 d")
    p.add_argument("--rows", default="", help="the probe's rows file (default: the one the probe ships to this machine)")
    p.add_argument("--adopted", action="store_true",
                   help="print each active lane's adopted model against the one its MCP tool serves; exit 1 when one differs with no reason recorded (#2334)")
    p.add_argument("action", nargs="?", default="", choices=("", "link"),
                   help="link makes the serving home's deploy a link into the eval home's releases, so the deploy switch can move it (#2553)")
    p.add_argument("--undo", action="store_true", help="with link: put the kept checkout back")
    p.add_argument("--drop-checkout", action="store_true", help="with link: delete the kept checkout once a move has verified on the link")
    p.add_argument("--reinstall", action="store_true", help="with link: reinstall the serving units on the link, for when the two virtual environments cannot be shown the same")
    p.set_defaults(func=cmd_serving)


def _adopted() -> int:
    try:
        with lent_store() as conn:
            report = lane_served.rows(conn)
    except Exception as exc:  # noqa: BLE001 - an unreadable store is the answer, not a crash
        return err(f"cannot compare adopted with served: {exc}")
    for ln in lane_served.lines(report):
        note(ln)
    emit(lanes=report)
    return 1 if lane_served.failed(report) else 0


def _report(rows: list, now: float) -> dict:
    """The report, each lane's last failure naming the queue jobs that ran on this machine through it. #2392."""
    try:
        with lent_store() as conn:
            return serving_probe.report(rows, now, lambda r: workqueue.running_between(r["at"], r["at"] + float(r.get("seconds") or 0), conn))
    except Exception as exc:  # noqa: BLE001 - an unreadable store is reported on each failure, not a crash
        def gone(r):
            raise exc
        return serving_probe.report(rows, now, gone)


def _link(a) -> int:
    from harness import serving_link
    if a.undo and a.drop_checkout:
        return err("--undo and --drop-checkout are different steps")
    got = serving_link.undo() if a.undo else serving_link.drop_checkout() if a.drop_checkout else serving_link.link(reinstall=a.reinstall)
    note(f"serving link {got['outcome']}: {got['detail']}")
    emit(**got)
    return 0 if got["outcome"] in serving_link.OK else 1


def cmd_serving(a) -> int:
    if getattr(a, "action", "") == "link":
        return _link(a)
    if getattr(a, "undo", False) or getattr(a, "drop_checkout", False) or getattr(a, "reinstall", False):
        return err("--undo, --drop-checkout and --reinstall go with `soh serving link`")
    if a.adopted:
        return _adopted()
    path = Path(a.rows) if a.rows else serving_probe.shipped_path()
    now = time.time()
    rows = serving_probe.load(path)
    if not rows:
        note(f"no probe rows in {path}: the probe has not run, or has not shipped here")
    rep = _report(rows, now)
    for ln in serving_probe.lines(rep, now, disk_clients.note(), disk_clients.queued_lanes()):
        note(ln)
    parked = lanes.parked_line()
    if parked:
        note(parked)
    for f, target in lanes.FOLLOWS.items():
        note(f"{f} follows {target}: it is probed and served with the {target} lane's model")
    from harness import case_supply
    try:
        supply = case_supply.summary()
    except ValueError as exc:
        supply = {}
        note(f"case supply: the record cannot be read: {exc}")
    for s in supply.values():
        note(case_supply.status_line(s))
    from harness import fseventsd
    try:
        fsev = fseventsd.readings(now - fseventsd.HISTORY_S)
        note(fseventsd.line(fsev, now))
    except ValueError as exc:
        fsev = []
        note(f"fseventsd: the record cannot be read: {exc}")
    try:
        acts = fseventsd.restarts(now - fseventsd.HISTORY_S)
        if acts:
            note(fseventsd.restart_line(acts, now))
    except ValueError as exc:
        acts = []
        note(f"fseventsd: the restart log cannot be read: {exc}")
    from harness import watchdog_beat
    try:
        beat = watchdog_beat.last()
        note(watchdog_beat.line(now, beat))
        stale = watchdog_beat.stale_since(now, beat) is not None
    except ValueError as exc:
        beat, stale = None, None
        note(f"watchdog: {exc}")
    from harness import serving_release
    release = serving_release.report()
    if release:
        note(serving_release.line(release))
    behind = serving_probe.stale(rows, serving_probe.digest())
    if behind:
        note(behind)
    held = serving_hold.reloads(now - 7 * 86400)
    for ln in serving_hold.lines(held):
        note(ln)
    emit(lanes=rep, case_supply=supply, reloads=held, watchdog={"beat": beat, "stale": stale}, fseventsd={"readings": fsev[-48:], "restarts": acts[-10:], "level": fseventsd.grade(fsev[-1]["rss_bytes"]) if fsev else None}, stale_probe=behind, release=release, parked=[ln for ln in lanes.ALL if lanes.is_parked(ln)], follows=dict(lanes.FOLLOWS))
    return 0
