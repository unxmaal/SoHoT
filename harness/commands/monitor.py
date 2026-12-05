"""`soh monitor render|install|status|alert`: machine monitoring through monit (#1485)."""
from __future__ import annotations

import re
import time

from harness.commands.common import emit, err, note


def cmd_monitor(a) -> int:
    from harness import monitor
    if a.action == "render":
        try:
            text = monitor.render(monitor.spec_here())
        except ValueError as exc:
            return err(str(exc))
        if a.json:
            emit(config=text)
        else:
            print(text)
        return 0
    if a.action == "install":
        try:
            got = monitor.install()
        except (monitor.InstallError, ValueError) as exc:
            return err(str(exc))
        s = got["spec"]
        note(f"wrote {got['rc']} and {got['plist']}; "
             + (f"monit already runs this config (pid {got['pid']}), left alone" if got["unchanged"] else
                f"monit loaded under launchd (pid {got['pid']})"))
        note(f"watching {s['data']}" + (f", {s['models']}" if s["models"] else "")
             + ", memory pressure" + "".join(f", {n} :{p}" for n, p in s["services"]))
        note(f"alerts post to {monitor.WEBHOOK}" if got["webhook"] else
             f"no {monitor.WEBHOOK} in {monitor.env_path()}: alerts go to the desktop and the morning brief only")
        emit(**got)
        return 0
    if a.action == "alert":
        if not a.kind:
            return err(f"soh monitor alert needs a kind: {', '.join(monitor.KINDS)}")
        try:
            got = monitor.alert(a.kind)
        except ValueError as exc:
            return err(str(exc))
        note(f"{got['message']} [desktop: {got['desktop']}; webhook: {got['webhook']}]")
        if got.get("du"):
            note(got["du"])
        emit(**got)
        return 0
    if a.action == "replay":
        return _replay(a)
    got = monitor.status()
    if a.problems and not a.json:
        for p in got["problems"]:
            print(p)
        return 0
    note(f"monit {'installed' if got['installed'] else 'NOT installed'}; config {got['rc']} "
         + {True: "current", False: "STALE", None: "absent"}[got["current"]]
         + f"; {'running' if got['running'] else 'NOT running'}")
    for ln in got["summary"]:
        note(f"  {ln}")
    for p in got["problems"]:
        note(f"warn: {p}")
    emit(**got)
    return 0


def _replay(a) -> int:
    """What the alert policy would have posted over the last days of monit.log and the alert log; reads both, writes nothing. #2310."""
    from datetime import datetime

    from harness import alert_policy as ap
    from harness import monitor, paths
    try:
        text = (paths.home() / "logs" / "monit.log").read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return err(f"monit.log is not readable: {exc}")
    events = ap.merged(ap.monit_events(text), monitor.alerts(0))
    stamps = re.findall(r"^\[(\d{4}-\d\d-\d\dT[\d:]+[+-]\d{4})\]", text, re.M)
    until = max([e["at"] for e in events] + ([datetime.strptime(stamps[-1], "%Y-%m-%dT%H:%M:%S%z").timestamp()] if stamps else [0.0]))
    start = until - a.days * 86400
    src = paths.deploy_checkout()
    if src is not None and (src / ".git").exists():
        from harness import deploy
        try:
            events += ap.unserved_events(deploy.main_history(src, start - 7 * 86400), deploy.served_records(), start)
        except deploy.DeployError as exc:
            note(f"main's history is not readable, so no not-serving outage is replayed: {exc}")
    for item in a.also:
        name, _, span = item.partition("=")
        kind, _, service = name.partition(":")
        begun, _, stop = span.partition(",")
        try:
            began = datetime.fromisoformat(begun).timestamp()
            events.append({"at": max(began, start), "kind": kind, "service": service,
                           "description": f"{service} since {begun} (not in the logs: given with --also)"})
            if stop:
                events.append({"at": datetime.fromisoformat(stop).timestamp(), "kind": monitor.RECOVERED, "service": service,
                               "description": "cleared"})
        except ValueError:
            return err(f"--also {item!r} is not KIND:SERVICE=START[,END] with ISO local times")
    events.sort(key=lambda e: e["at"])
    got = ap.replay(events, start, until, lead_s=(monitor.cycles(monitor.SERVICE_DOWN_S) - 1) * monitor.CYCLE_S,
                    step=monitor.CYCLE_S)
    for at, said in got["posts"]:
        note(f"{time.strftime('%m-%d %H:%M', time.localtime(at))}  {said}")
    note(f"{got['events']} alert(s) in {a.days:g} days to {time.strftime('%m-%d %H:%M', time.localtime(until))}: "
         f"{len(got['posts'])} Discord post(s); open at the end: {got['open'] or 'none'}; held, not yet posted: {got['still_held'] or 'none'}")
    emit(**{**got, "posts": [{"at": at, "text": said} for at, said in got["posts"]]})
    return 0
