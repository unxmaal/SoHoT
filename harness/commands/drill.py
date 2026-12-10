"""`soh drill hostile|report`: the live hostile-eval drill of #2322 and its verdict."""
from __future__ import annotations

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
