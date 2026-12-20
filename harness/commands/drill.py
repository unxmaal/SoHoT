"""`soh drill hostile|report|accept`: the live hostile-eval drill of #2322, its verdict and the serving split's acceptance check (#2532)."""
from __future__ import annotations

from harness import serving_accept
from harness.commands.common import emit, err, note


def add_parser(sub) -> None:
    p = sub.add_parser("drill", help="the hostile-eval drill of #2322: a batch eval job that loads a model, floods the "
                       "gateway and fills memory until pressure reaches warn, inside a free-memory floor and a cap")
    verbs = p.add_subparsers(dest="drill_verb", required=True)
    h = verbs.add_parser("hostile", help="run the drill as a queued eval job: queue it with `soh jobs add --resource gpu "
                         "-- uv run soh drill hostile --out <home>/drills/<id>`; refuses unless pressure is normal and "
                         "free memory covers the floor plus the cap; a STOP file in --out ends it")
    h.add_argument("--out", default="", help="the run directory, absolute so the watchdog finds its progress file (default: a new one under drills/)")
    h.set_defaults(func=cmd_hostile)
    r = verbs.add_parser("report", help="judge a drill against the probe rows, watchdog rows and queue as they stand now; "
                         "PENDING until 30 min after the run ended")
    r.add_argument("id", help="the drill's directory name under drills/, or its path")
    r.set_defaults(func=cmd_report)
    acc = verbs.add_parser("accept", help="the serving split's acceptance check (#2322): every active lane keeps serving while the hostile drill runs")
    modes = acc.add_subparsers(dest="accept_mode", required=True)
    sim = modes.add_parser("simulate", help="run the whole check offline on a simulated machine; exit 1 when it fails, so --break must exit 1")
    sim.add_argument("--break", dest="plant", default="", help="plant one fault the check must catch: " + ", ".join(sorted(serving_accept.BREAKS)))
    sim.add_argument("--out", default="", help="keep the simulated run's records here (default: a scratch directory, removed)")
    sim.set_defaults(func=cmd_accept_simulate)
    base = modes.add_parser("baseline", help="live: is every active lane's probe green for the last hour; prints the command that queues the drill")
    base.set_defaults(func=cmd_accept_baseline)
    jd = modes.add_parser("judge", help="live: judge a finished drill, the probe rows, capacity.json and both homes' units; PENDING until its window closes")
    jd.add_argument("id", help="the drill's directory name under drills/")
    jd.set_defaults(func=cmd_accept_judge)


def cmd_hostile(a) -> int:
    from harness import drill_live
    rc, rec = drill_live.hostile(a.out, say=lambda *x: note(*x, flush=True))
    emit(rc == 0, id=rec.get("id"), outcome=rec.get("outcome"), abort=rec.get("abort"), kill_file=rec.get("kill_file"))
    return rc


def cmd_report(a) -> int:
    from harness import drill_live
    try:
        got, rc = drill_live.report(a.id, say=note)
    except (OSError, ValueError) as exc:
        return err(f"drill report {a.id}: {exc}")
    emit(**got)
    return rc


def cmd_accept_simulate(a) -> int:
    try:
        got, rc = serving_accept.run_simulation(a.plant or None, a.out, say=note)
    except ValueError as exc:
        return err(str(exc))
    emit(overall=got["overall"], failed=serving_accept.failed(got))
    return rc


def cmd_accept_baseline(a) -> int:
    import time
    from harness.commands.common import lent_store
    try:
        with lent_store() as conn:
            got = serving_accept.baseline_now(serving_accept.live_facts(conn))
    except Exception as exc:  # noqa: BLE001 - an unreadable store is the answer, not a crash
        return err(f"accept baseline: {exc}")
    note(f"{'PASS' if got['ok'] else 'FAIL'} {got['name']}: {got['evidence']}")
    if got["ok"]:
        note("queue the drill with: " + serving_accept.queue_command(f"hostile-{time.strftime('%Y%m%d-%H%M%S')}"))
    emit(got["ok"], evidence=got["evidence"])
    return 0 if got["ok"] else 1


def cmd_accept_judge(a) -> int:
    try:
        got, rc = serving_accept.run_live(a.id, say=note)
    except (OSError, ValueError) as exc:
        return err(f"accept judge {a.id}: {exc}")
    emit(**got)
    return rc
