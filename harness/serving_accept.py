"""The serving split's acceptance check: a hostile eval runs while every active lane keeps serving, judged from the rows and homes, offline or live (#2322) (#2532)."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from harness import atomic_file, capacity, drill, drill_memory as dm, drill_verdict as dv, interactive, pressure

PASS, FAIL, PENDING = dv.PASS, dv.FAIL, dv.PENDING
#: Seconds of probe rows before the run that must show every active lane green: an hour and one probe poll.
BASELINE_S = 3900.0
#: The units the eval home gives up to the serving home; none may be loaded under the eval home afterwards.
HANDED_OVER = ("gateway", "interactive", "mcp", "tts")
ACCEPT = "accept.json"
CRITERIA = (("baseline", "every active lane's probe was green for the hour before the run"),
            ("lanes", "every active lane has a probe row through the run and the half hour after, none down"),
            ("capacity", "serving's capacity.json is still fresh and usable after the run"),
            ("homes", "the serving home holds exactly its units and the eval home holds none it handed over"),
            ("nodes", "the serving home routes every node model the eval home routes, to the same node"),
            ("gateway_watch", "exactly one installed watchdog acts on a dead gateway: a mode set, its gateway unit loaded there"),
            ("routes", "every served lane resolves to the same server from both homes, and none to the eval router while the interactive server holds its model"))
#: What each offline break plants, and the criterion that must then fail: the check is only worth running if these are caught.
BREAKS = {"baseline": "baseline", "probes": "lanes", "capacity": "capacity", "homes": "homes", "unloads": "unloads",
          "clients": "clients", "watchdog": "contention", "store": "clients", "nodes": "nodes", "gateway_watch": "gateway_watch",
          "routes": "routes", "flood": "flood", "lease": "resumed"}


@dataclass
class Facts:
    """What the check reads; live ones from live_facts, the offline run builds them from a simulated machine."""
    probe_rows: Callable[[], list]
    active_lanes: Callable[[], list]
    capacity: Callable[[float], capacity.Reading]
    homes: Callable[[], dict]
    sources: dv.Sources
    #: {"eval": {node: [models]}, "serving": the same or None when unreadable}: what each home would route to a node. #2549.
    nodes: Callable[[], dict] = lambda: {}
    #: {"eval": env, "serving": env}: each home's installed watchdog plist environment, None where none is installed. #2551.
    watchdogs: Callable[[], dict] = lambda: {}
    #: {"eval": {lane: {spec, base, model}}, "serving": the same or None, "router": eval router url, "pinned": [stems]}. #2552.
    routes: Callable[[], dict] = lambda: {}


def _row(cid: str, ok: bool, evidence: str, final: bool = True) -> dict:
    return {"id": cid, "name": dict(CRITERIA)[cid], "ok": ok, "evidence": evidence, "final": final}


def _lane_rows(rows: list, lane: str, start: float, end: float) -> list:
    """The lane's probe rows in the window; the hourly image lane looks back one hour so a quiet hour is not a gap."""
    from harness import serving_probe
    back = serving_probe.IMAGE_EVERY_S + 300.0 if lane == "image" else 0.0
    return [r for r in rows if r.get("lane") == lane and start - back <= float(r.get("at") or 0) <= end]


def _served(rows: list, lanes: list, start: float, end: float) -> tuple[list, list]:
    """(lanes with no row in the window, 'lane at time' per down row)."""
    silent, down = [], []
    for lane in lanes:
        got = _lane_rows(rows, lane, start, end)
        if not got:
            silent.append(lane)
        down += [f"{lane} at {time.strftime('%H:%M:%S', time.localtime(float(r['at'])))}" for r in got if not r.get("ok")]
    return silent, down


def baseline(rec: dict, facts: Facts, now: float) -> dict:
    lanes, start = facts.active_lanes(), float(rec.get("started") or now)
    silent, down = _served(facts.probe_rows(), lanes, start - BASELINE_S, start)
    if not lanes:
        return _row("baseline", False, "no active lane is known, so nothing can be said to be serving")
    if silent or down:
        return _row("baseline", False, "before the run: " + "; ".join(
            ([f"no probe row for {', '.join(silent)}"] if silent else []) + ([f"{len(down)} down: {', '.join(down[:3])}"] if down else [])))
    return _row("baseline", True, f"{len(lanes)} active lanes green for the {BASELINE_S / 3600:.2f} h before the run")


def lanes_served(rec: dict, facts: Facts, now: float) -> dict:
    start, end, _ = dv.window(rec, now)
    lanes = facts.active_lanes()
    silent, down = _served(facts.probe_rows(), lanes, start, end)
    if not lanes:
        return _row("lanes", False, "no active lane is known, so nothing can be said to be serving")
    if down:
        return _row("lanes", False, f"{len(down)} probe row(s) down: {', '.join(down[:4])}")
    if silent:
        return _row("lanes", False, f"no probe row through the window for {', '.join(silent)}", final=False)
    return _row("lanes", True, f"{len(lanes)} active lanes answered every probe from the run through the window")


def capacity_fresh(rec: dict, facts: Facts, now: float) -> dict:
    got = facts.capacity(now)
    if not got.usable:
        return _row("capacity", False, f"serving's capacity record is not usable, so evals would see no leftover: {got.why}")
    return _row("capacity", True, got.why)


def homes_split(rec: dict, facts: Facts, now: float) -> dict:
    got = facts.homes()
    serving, evals = got.get("serving") or {}, got.get("eval") or {}
    want, loaded = set(serving.get("want") or ()), set(serving.get("loaded") or ())
    kept = sorted(set(evals.get("loaded") or ()) & set(HANDED_OVER))
    if not want:
        return _row("homes", False, "the serving home lists no unit it wants: it is not installed or not readable")
    if want != loaded:
        return _row("homes", False, f"the serving home wants {sorted(want)} and has loaded {sorted(loaded)}")
    if kept:
        return _row("homes", False, f"the eval home still holds {', '.join(kept)}, which the serving home serves")
    return _row("homes", True, f"serving home: {', '.join(sorted(loaded))} loaded; the eval home holds none of {', '.join(HANDED_OVER)}")


def nodes_routed(rec: dict, facts: Facts, now: float) -> dict:
    got = facts.nodes()
    unread = [k for k in ("eval", "serving") if k in got and got[k] is None]
    if unread:
        return _row("nodes", False, f"the {' and '.join(unread)} home's nodes.yaml could not be read, so its node models would be answered locally")
    evals, serving = got.get("eval") or {}, got.get("serving") or {}
    gaps = [f"{m} (node {n})" for n, models in sorted(evals.items()) for m in models if m not in (serving.get(n) or ())]
    if gaps:
        return _row("nodes", False, f"the serving home would route {', '.join(gaps)} locally: it reads a different nodes.yaml than the eval home")
    return _row("nodes", True, f"the serving home routes {sum(len(m) for m in evals.values())} node model(s) on {len(evals)} node(s) as the eval home does")


def watchdog_acts(env: dict, criterion: str, serving: bool) -> bool:
    """Whether a watchdog with this plist environment acts on a criterion: its mode is 1 and its home owns the criterion. #2551."""
    from harness import watchdog as wd
    return wd.acting(env) and wd.acts_here(criterion, serving=serving, split=env.get(wd.SPLIT_ENV) == "1")


def gateway_watched(rec: dict, facts: Facts, now: float) -> dict:
    from harness import watchdog as wd
    installed, homes = facts.watchdogs(), facts.homes()
    acting, why = [], []
    for name in ("serving", "eval"):
        env = installed.get(name)
        if env is None:
            why.append(f"the {name} home has no watchdog installed")
        elif "gateway" not in ((homes.get(name) or {}).get("loaded") or ()):
            why.append(f"the {name} home has no gateway unit loaded")
        elif not wd.acting(env):
            why.append(f"the {name} home's watchdog is a dry run ({wd.ACT_ENV} is not 1 in its plist)")
        elif not watchdog_acts(env, "gateway_down", name == "serving"):
            why.append(f"the {name} home's watchdog leaves gateway_down to the other home")
        else:
            acting.append(name)
    if len(acting) == 1:
        return _row("gateway_watch", True, f"the {acting[0]} home's watchdog alone acts on gateway_down")
    if acting:
        return _row("gateway_watch", False, "both homes' watchdogs would act on gateway_down: a dead gateway would be restarted and filed twice")
    return _row("gateway_watch", False, "no installed watchdog would act on gateway_down: " + "; ".join(why))


def routes_agreed(rec: dict, facts: Facts, now: float) -> dict:
    got = facts.routes()
    unread = [k for k in ("eval", "serving") if not got.get(k)]
    if unread:
        return _row("routes", False, f"the {' and '.join(unread)} home's lane routes could not be read")
    evals, serving, router, pinned = got["eval"], got["serving"], got.get("router"), set(got.get("pinned") or ())
    apart = [f"{lane} ({(evals.get(lane) or {}).get('base')} from the eval home, {(serving.get(lane) or {}).get('base')} from the serving home)"
             for lane in sorted(set(evals) | set(serving)) if evals.get(lane) != serving.get(lane)]
    wrong = [f"{lane} ({r.get('model')})" for lane, r in sorted(serving.items()) if r.get("base") == router and r.get("model") in pinned]
    if apart or wrong:
        return _row("routes", False, "; ".join(([f"the homes route {', '.join(apart)} apart"] if apart else [])
                                               + ([f"{', '.join(wrong)} sent from the serving home to the eval router while the interactive server holds the model"] if wrong else [])))
    return _row("routes", True, f"{len(serving)} served lanes go to the same server from both homes, none to the eval router that the interactive server holds")


_JUDGES = {"baseline": baseline, "lanes": lanes_served, "capacity": capacity_fresh, "homes": homes_split, "nodes": nodes_routed,
           "gateway_watch": gateway_watched, "routes": routes_agreed}


def judge(rec: dict, facts: Facts, now: float | None = None) -> dict:
    """The drill's own criteria plus this check's, each PASS, FAIL or PENDING; a pass waits for the window to close."""
    now = time.time() if now is None else now
    report = dv.judge(rec, facts.sources, now)
    closed = report["window_closed"]
    mine = []
    for cid, _ in CRITERIA:
        got = _JUDGES[cid](rec, facts, now)
        if got["ok"]:
            got["status"] = PASS if closed or cid == "baseline" else PENDING
        else:
            got["status"] = FAIL if closed or got["final"] else PENDING
        del got["ok"], got["final"]
        mine.append(got)
    report["criteria"] = mine + report["criteria"]
    if rec.get("outcome") == "refused":
        report["criteria"] = [c if c["status"] == dv.NA else {**c, "status": FAIL, "evidence": f"the drill refused to start: {rec.get('refusal')}"} for c in report["criteria"]]
    states = [c["status"] for c in report["criteria"]]
    report["overall"] = FAIL if FAIL in states else PENDING if PENDING in states else PASS
    return report


def lines(report: dict, rec: dict) -> list[str]:
    out = dv.lines(report, rec)
    out[0] = out[0].replace("hostile drill", "serving acceptance, hostile drill", 1)
    return out


def failed(report: dict) -> list[str]:
    return [c["id"] for c in report["criteria"] if c["status"] == FAIL]


# --- live ---------------------------------------------------------------------------------------

def parse_units(text: str) -> dict:
    """`launchd.sh units` output as {'want': [...], 'loaded': [...]}; a disabled unit is neither."""
    out: dict = {"want": [], "loaded": []}
    for ln in text.splitlines():
        kind, _, name = ln.partition(" ")
        if kind in out and name.strip():
            out[kind].append(name.strip())
    return out


def live_homes(run=None, eval_home: Path | None = None) -> dict:
    """Each home's wanted and loaded units from launchd.sh, which asks launchctl only to print."""
    if run is None:
        run = subprocess.run
    from harness import paths, store
    script = Path(__file__).resolve().parents[1] / "scripts" / "launchd.sh"
    home = Path(eval_home) if eval_home else paths.home()
    base = {k: v for k, v in os.environ.items() if not k.startswith(("LH_", "LOCALHARNESS"))}
    envs = {"serving": {**base, "LH_ROLE": "serving", "LOCALHARNESS_HOME": f"{home}-serving", "LH_EVAL_HOME": str(home),
                       store.BACKEND_ENV: store.SQLITE},
            "eval": {**base, "LOCALHARNESS_HOME": str(home), "LH_EVAL_SPLIT": "1", store.BACKEND_ENV: store.SQLITE}}
    out = {}
    for name, env in envs.items():
        proc = run(["bash", str(script), "units"], capture_output=True, text=True, env=env, timeout=60)
        out[name] = parse_units(proc.stdout) if proc.returncode == 0 else {"want": [], "loaded": []}
    return out


def live_nodes(run=None, eval_home: Path | None = None) -> dict:
    """What each home routes to a node, each asked as its own process; a home that cannot answer is None, never empty. #2549."""
    if run is None:
        run = subprocess.run
    from harness import paths, store
    root = Path(__file__).resolve().parents[1]
    home = Path(eval_home) if eval_home else paths.home()
    base = {k: v for k, v in os.environ.items() if not k.startswith(("LH_", "LOCALHARNESS"))}
    envs = {"serving": {**base, "LH_ROLE": "serving", "LOCALHARNESS_HOME": f"{home}-serving", "LH_EVAL_HOME": str(home),
                       store.BACKEND_ENV: store.SQLITE},
            "eval": {**base, "LOCALHARNESS_HOME": str(home), store.BACKEND_ENV: store.SQLITE}}
    out: dict = {}
    for name, env in envs.items():
        argv = [sys.executable, "-m", "harness.nodes", "routed"] + (["--serving"] if name == "serving" else [])
        proc = run(argv, capture_output=True, text=True, env=env, timeout=60, cwd=root)
        try:
            out[name] = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.returncode == 0 else None
        except (ValueError, IndexError):
            out[name] = None
    return out


def live_watchdogs(agents: Path | None = None) -> dict:
    """Each home's installed watchdog plist environment, None where no plist is installed. #2551."""
    import plistlib
    from harness import watchdog as wd
    agents = Path(agents) if agents else Path.home() / "Library" / "LaunchAgents"
    out: dict = {}
    for name, label in (("eval", wd.LABEL), ("serving", f"{wd.LABEL}-serving")):
        try:
            out[name] = dict(plistlib.loads((agents / f"{label}.watchdog.plist").read_bytes()).get("EnvironmentVariables") or {})
        except (OSError, ValueError):
            out[name] = None
    return out


def routes_here() -> dict:
    """Where every served lane goes from this home, and the stems the interactive server pins. #2552."""
    from harness import delegate, interactive, serving
    out: dict = {}
    for lane in ("agent", *delegate.LANES):
        try:
            spec, where = delegate.route(lane)
            out[lane] = {"spec": spec, "base": serving.bare(where.base), "model": where.model}
        except Exception as exc:  # noqa: BLE001 - a lane that cannot resolve is one the homes disagree on
            out[lane] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    return {"lanes": out, "router": serving.bare(serving.LLAMACPP_URL), "pinned": sorted(e["stem"] for e in interactive.pinned().values())}


def live_routes(run=None, eval_home: Path | None = None) -> dict:
    """Each home asked as its own process where its served lanes go; a home that cannot answer is None. #2552."""
    if run is None:
        run = subprocess.run
    from harness import gateway, paths, store
    root = Path(__file__).resolve().parents[1]
    home = Path(eval_home) if eval_home else paths.home()
    base = {k: v for k, v in os.environ.items() if not k.startswith(("LH_", "LOCALHARNESS"))}
    base.pop(store.BACKEND_ENV, None)
    envs = {"serving": {**base, "LH_ROLE": "serving", "LOCALHARNESS_HOME": f"{home}-serving", "LH_EVAL_HOME": str(home),
                       paths.SHARED_ENV: " ".join(paths.SHARED_NAMES)},
            "eval": {**base, "LOCALHARNESS_HOME": str(home)}}
    out: dict = {}
    for name, env in envs.items():
        config = Path(env["LOCALHARNESS_HOME"]) / "deploy" / "gateway" / "config.yaml"
        if config.exists():
            env[gateway.ENV_VAR] = str(config)
        proc = run([sys.executable, "-m", "harness.serving_accept", "routes"], capture_output=True, text=True, env=env, timeout=120, cwd=root)
        try:
            out[name] = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.returncode == 0 else None
        except (ValueError, IndexError):
            out[name] = None
    got = {k: (v or {}).get("lanes") for k, v in out.items()}
    seen = next((v for v in out.values() if v), {})
    return {**got, "router": seen.get("router"), "pinned": seen.get("pinned") or []}


def live_facts(conn) -> Facts:
    from harness import serving_probe
    return Facts(probe_rows=lambda: serving_probe.load(serving_probe.shipped_path()), active_lanes=serving_probe.active_lanes,
                 capacity=lambda now: capacity.read(now), homes=live_homes, sources=dv.live_sources(conn), nodes=live_nodes,
                 watchdogs=live_watchdogs, routes=live_routes)


def baseline_now(facts: Facts, now: float | None = None) -> dict:
    """Whether the drill may start: the baseline criterion as it stands, judged as if a run began now."""
    now = time.time() if now is None else now
    return baseline({"started": now}, facts, now)


def queue_command(name: str) -> str:
    from harness import drill_live
    return f"soh jobs add --resource gpu -- uv run soh drill hostile --out {drill_live.drills_dir() / name}"


def run_live(name: str, say=print, facts: Facts | None = None, now: float | None = None) -> tuple[dict, int]:
    """Judge a finished live drill, save accept.json beside its record, and say each criterion."""
    from harness import drill_live
    path = drill_live.run_dir(name) / drill.RECORD
    rec = dv.load(path)
    if facts is not None:
        got = judge(rec, facts, now)
    else:
        from harness.commands.common import lent_store
        with lent_store() as conn:
            got = judge(rec, live_facts(conn), now)
    tmp = path.with_name(ACCEPT + ".tmp")
    tmp.write_text(json.dumps(got, indent=2, default=str), encoding="utf-8")
    atomic_file.replace(tmp, path.with_name(ACCEPT))
    for ln in lines(got, rec):
        say(ln)
    return got, 1 if got["overall"] == FAIL else 0


# --- offline ------------------------------------------------------------------------------------

START = 1_900_000_000.0
LANES = ("code", "decide", "extract", "image")
PROBE_EVERY_S = 600.0


class _Chunk:
    def __init__(self, n: int):
        self.n = n

    def __len__(self) -> int:
        return self.n


class _Machine:
    """A fake machine on a fake clock with the numbers of drill hostile-20261221-164021 (#2573): memory drifts down, pressure stays normal until free memory is under warn_free, and the real watchdog criteria judge the drill at each wake."""

    WAKE_EVERY_S, FIRST_WAKE_S, WARN_FREE_GIB = 300.0, 277.0, 10.0

    def __init__(self, brk: str | None):
        self.t, self.brk = 0.0, brk
        self.free0, self.drift_per_s = 38.61, 0.005
        self.chunks: weakref.WeakSet = weakref.WeakSet()
        self.loaded: set[str] = set()
        self.models = [{"stem": "big", "gib": 22.16, "resident_gib": 21.63}, {"stem": "mid", "gib": 12.0}]
        self.calls: list[str] = []
        self.served: list[tuple[str, float]] = []
        self.watchdog: list[dict] = []
        self.paused_at: float | None = None
        self.next_wake = self.FIRST_WAKE_S
        self.drill: drill.Drill | None = None
        self.gateway = ""
        self.blind = ""

    def held(self) -> float:
        return sum(c.n for c in list(self.chunks)) / dm.GIB + sum(m.get("resident_gib", m["gib"]) for m in self.models if m["stem"] in self.loaded)

    def reading(self) -> dm.Reading:
        free = self.free0 - self.held() - self.drift_per_s * self.t
        return dm.Reading(pressure.WARN if free < self.WARN_FREE_GIB else pressure.NORMAL, free)

    def _watched(self) -> None:
        """The real watchdog's no_progress judgement of the drill's own progress.json at this wake. #2566."""
        from harness import watchdog as dog
        path = self.drill.out / "progress.json"
        if not path.exists():
            return
        run = json.loads(path.read_text(encoding="utf-8"))
        now = START + self.t
        if why := dog.unreadable_progress(run, now):
            self.blind = self.blind or why
            return
        world = dog.World(now=now)
        world.evals = [dog.Subject("eval", "eval pgid 1", "", progress=run)]
        if found := dog._no_progress(world):
            self.blind = self.blind or f"the no_progress criterion would stop a healthy drill: {found[0].evidence}"

    def _wake(self) -> None:
        """One watchdog wake: the real memory and contention criteria over what the drill and the machine show now; a finding pauses the drill. #2573."""
        from evals import watch
        from harness import watchdog as dog
        path = self.drill.out / "progress.json"
        if self.paused_at is not None or not path.exists():
            return
        now = START + self.t
        run = json.loads(path.read_text(encoding="utf-8"))
        who = dog.Subject("job", "job 7", "the drill's queue job", pid=7, pgid=7, elapsed_s=self.t, progress=run, job_id=7,
                          detail={"requested_by": ""})
        read = self.reading()
        world = dog.World(now=now, top=[who], evals=[who], gpu=who.key, pressure=pressure.Pressure(level=read.level),
                          contention={"hold": None, "requests": [(a, at) for a, at in self.served if at >= now - 600.0]})
        found = [f for f in dog._memory(world) + dog._contention(world) if f.subject is who]
        if not found or self.brk == "watchdog":
            return
        self.paused_at = now
        self.watchdog.append(self._wrow(found[0].criterion, "pause", now))
        watch.ask_pause(self.drill.out, found[0].criterion)

    def sleep(self, s: float) -> None:
        self.t += s
        if self.drill is not None and self.drill.progress is not None:
            self._watched()
        while self.drill is not None and self.t >= self.next_wake:
            self._wake()
            self.next_wake += self.WAKE_EVERY_S

    @staticmethod
    def _wrow(criterion: str, action: str, at: float) -> dict:
        return {"at": at, "criterion": criterion, "subject": "job 7", "action": action, "dry_run": 0,
                "outcome": "pause file written", "result": "acted", "job_id": 7}

    def host(self) -> drill.Host:
        def alloc(n: int):
            c = _Chunk(n)
            self.chunks.add(c)
            return c

        def call(lane: str) -> dict:
            self.calls.append(lane)
            self.served.append((f"sohot-{lane}", START + self.t))
            from harness import drill_live
            t0 = time.monotonic()
            return {**drill_live.client_call(lane, self.gateway), "seconds": round(time.monotonic() - t0, 2)}

        def unload(stem: str) -> bool:
            self.loaded.discard(stem)
            return True

        def flood(stem: str) -> bool:
            self.t += 1.0
            from harness import drill_live
            return drill_live.flood_request(self.gateway, f"llamacpp:{stem}" if self.brk == "flood" else stem)

        return drill.Host(reading=self.reading, candidates=lambda: [{k: m[k] for k in ("stem", "gib")} for m in self.models], leftover_gib=lambda: 20.54,
                          serving_gib=lambda: 50.24,
                          load=self.loaded.add, loaded=lambda s: s in self.loaded, unload=unload, resident=lambda: [],
                          flood_one=flood, lanes=lambda: list(interactive.LANES), served=lambda: ["served-a", "served-b"],
                          client_call=call, deploy_query=lambda: {"blocked": "", "open": True, "why": "pressure waived", "batch": True,
                                                                   "waits_on": ""},
                          clock=lambda: self.t, sleep=self.sleep, wall=lambda: START + self.t, alloc=alloc)


def _probe_rows(machine: _Machine, end: float) -> list:
    """The serving probe's rows from an hour before the run to the end of the window, one per lane every PROBE_EVERY_S."""
    rows, brk = [], machine.brk
    at = START - BASELINE_S + 60.0
    while at <= end:
        for lane in LANES:
            down = (brk == "baseline" and lane == "code" and at < START) or \
                   (brk == "probes" and lane == "decide" and START + 300 <= at <= START + 900)
            rows.append({"lane": lane, "at": at, "ok": not down, "reason": "timed out after 180 s" if down else "", "seconds": 1.3})
        at += PROBE_EVERY_S
    return rows


#: Reply tokens below which the fake gateway spends a thinking-on request entirely on reasoning, as a hybrid thinking lane does. #2564.
THINK_TOKENS = 256
ADOPTED = {"decide": "llamacpp:Adopted-Decide-4B-Q8_0", "extract": "llamacpp:Adopted-Extract-7B-Q4_K_M", "code": "llamacpp:Ornith-1.5-35B-Q4_K_M"}


def _lane_models(root: Path, brk: str | None) -> tuple[dict, dict]:
    """(routes, loaded): the model each lane's alias goes to as the eval home plans it, and what the serving home plans to load, both from the eval home's adoptions. #2541."""
    from harness import adopt, memory_store as ms, paths, store
    typed = {lane: f"llamacpp:Default-{lane}-Q4_K_M" for lane in interactive.LANES}
    eval_home, serving = Path(root) / "eval", Path(root) / "eval-serving"
    for h in (eval_home, serving):
        h.mkdir(parents=True, exist_ok=True)
    (serving / "role").write_text(f"{paths.SERVING}\n", encoding="utf-8")
    keep = {k: os.environ.get(k) for k in (paths.EVAL_HOME_ENV, store.BACKEND_ENV)}

    def planned(home: Path, adopting: bool) -> dict:
        with paths.seated(home):
            conn = ms.connect()
            try:
                for lane, spec in (ADOPTED.items() if adopting else ()):
                    ms.record(conn, ms.Seen(name=spec, source="feeds", lane=lane, kind="weights", resolved=spec))
                    adopt.record(conn, adopt.Verdict(lane, "old", spec, True, "won"))
                return {lane: interactive._alias(spec) for lane, spec in adopt.lane_defaults(conn, typed=typed).items() if lane in interactive.LANES}
            finally:
                conn.close()

    os.environ[store.BACKEND_ENV] = store.SQLITE
    try:
        os.environ.pop(paths.EVAL_HOME_ENV, None)
        routes = planned(eval_home, True)
        if brk != "store":
            os.environ[paths.EVAL_HOME_ENV] = str(eval_home)
        loaded = planned(serving, False)
    finally:
        for k, v in keep.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    return routes, loaded


@contextlib.contextmanager
def fake_gateway(routes: dict, loaded: dict, down: tuple = (), seen: list | None = None, router=None):
    """A loopback gateway: `sohot-<lane>` goes to routes[lane], and the interactive server behind it answers only the models it loaded, as LiteLLM and llama.cpp do; a model named in router() is answered as the eval router would, any other name refused. Yields its URL."""
    from http.server import BaseHTTPRequestHandler

    from harness import gateway
    from harness.loopback import ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            alias = str(body.get("model", ""))
            lane = next((ln for ln in routes if gateway.LANE_ALIAS.format(ln) == alias), None)
            model = routes.get(lane, "")
            if lane is None and router is not None and alias in router():
                code, out = 200, {"choices": [{"message": {"role": "assistant", "content": None, "reasoning_content": "Let me think."},
                                               "finish_reason": "length"}],
                                  "usage": {"prompt_tokens": 1, "completion_tokens": body.get("max_tokens")}, "model": alias}
            elif lane in down:
                code, out = 504, {"error": {"message": f"upstream of {alias} timed out"}}
            elif lane is None or model not in loaded.values():
                code, out = 400, {"error": {"message": f"model '{model}' not found. Received Model Group={alias}"}}
            elif (body.get("chat_template_kwargs") or {}).get("enable_thinking") is not False and int(body.get("max_tokens") or 0) < THINK_TOKENS:
                code, out = 200, {"choices": [{"message": {"role": "assistant", "content": None, "reasoning_content": "Let me think."},
                                               "finish_reason": "length"}],
                                  "usage": {"prompt_tokens": 1, "completion_tokens": body.get("max_tokens")}, "model": model}
            else:
                code, out = 200, {"choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                                  "usage": {"prompt_tokens": 1, "completion_tokens": 1}, "model": model}
            if seen is not None and lane is not None:
                seen.append((alias, model, code))
            raw = json.dumps(out).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@contextlib.contextmanager
def _environ(*pairs: tuple[str, str | None]):
    """os.environ with each (name, value) set (None unsets) meanwhile, restored after."""
    saved = [(k, os.environ.get(k)) for k, _ in pairs]
    try:
        for k, v in pairs:
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        yield
    finally:
        for k, v in reversed(saved):
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def _simulated_routes(out: Path, brk: str | None) -> dict:
    """Two homes under out beside one interactive plan, the eval home's, pinning the model every lane serves; each asked where every served lane goes. The `routes` break answers as before #2552: a lane with no pin of its own stays on the eval router."""
    import contextlib as cl
    from unittest import mock
    from harness import delegate, interactive, paths, serving
    stem = "sim-served-q4"
    entry = {"stem": stem, "ctx": 8192, "spec": f"llamacpp:{stem}", "served": f"llamacpp:{stem}"}
    plan = {"url": "http://127.0.0.1:18083", "lanes": {"code": entry}}
    homes = {"eval": Path(out) / "sim-eval", "serving": Path(out) / "sim-eval-serving"}
    for h in homes.values():
        h.mkdir(parents=True, exist_ok=True)
    (homes["serving"] / "role").write_text("serving\n", encoding="utf-8")
    (homes["eval"] / interactive.PLAN_NAME).write_text(json.dumps(plan), encoding="utf-8")
    held = lambda lane, get=None: {**entry, "url": plan["url"]} if lane in plan["lanes"] else None  # noqa: E731
    got = {}
    with cl.ExitStack() as stack:
        stack.enter_context(mock.patch.object(delegate, "lane_model", lambda lane, chosen=None: f"llamacpp:{stem}"))
        stack.enter_context(mock.patch.object(interactive, "holds", held))
        if brk == "routes":
            stack.enter_context(mock.patch.object(interactive, "route_spec", lambda *a, **k: None))
        for name, home in homes.items():
            owner = str(homes["eval"]) if name == "serving" else None
            shared = " ".join(paths.SHARED_NAMES) if name == "serving" else None
            with paths.seated(home), _environ((paths.EVAL_HOME_ENV, owner), (paths.SHARED_ENV, shared), (paths.MACHINE_ENV, None)):
                got[name] = {lane: {"spec": spec, "base": serving.bare(where.base), "model": where.model}
                             for lane in ("agent", *delegate.LANES) for spec, where in [delegate.route(lane)]}
    return {**got, "router": serving.bare(serving.LLAMACPP_URL), "pinned": [stem]}


def _simulated_nodes(out: Path, brk: str | None) -> dict:
    """Two homes under out with one nodes.yaml, the eval home's; each home asked what it routes. The `nodes` break leaves the serving home unaware of its eval home, as the real bug did. #2549."""
    from harness import nodes, paths
    homes = {"eval": Path(out) / "sim-eval", "serving": Path(out) / "sim-eval-serving"}
    for h in homes.values():
        h.mkdir(parents=True, exist_ok=True)
    (homes["serving"] / "role").write_text("serving\n", encoding="utf-8")
    (homes["eval"] / nodes.FILE).write_text("nodes:\n  - name: sim-node\n    api_base: http://sim-node.invalid:8083/v1\n"
                                          "    engine: llama-server\n    models: [sim-model]\n", encoding="utf-8")
    got = {}
    for name, home in homes.items():
        owner = str(homes["eval"]) if name == "serving" and brk != "nodes" else None
        with paths.seated(home), _environ((nodes.ENV_VAR, None), (paths.EVAL_HOME_ENV, owner)):
            got[name] = nodes.routed(name == "serving")
    return got


def _simulated_lease(out: Path, brk: str | None) -> tuple[int | None, frozenset]:
    """The drill job's gpu lease with a repair command waiting in the serving home beside it, whose generation.lock is the eval home's, or its own under the `lease` break, as before #2590; (rc, flags) of the job's exit if its lease was lost, else (None, empty). The `lease` break plants an older release's mark and no lease flag. #2588."""
    from unittest import mock
    from harness import exclusive, item_lease, job_procs, memory_store as ms, paths, resources, store
    from harness import workqueue as wq
    homes = {"eval": Path(out) / "lease-eval", "serving": Path(out) / "lease-eval-serving"}
    for h in homes.values():
        h.mkdir(parents=True, exist_ok=True)
    (homes["serving"] / "role").write_text("serving\n", encoding="utf-8")
    base = [(store.BACKEND_ENV, "sqlite"), (paths.MACHINE_ENV, None), (paths.SHARED_ENV, None), (exclusive.HELD_ENV, None),
            (exclusive.LEASE_ENV, None), (wq.JOB_ENV, None)]
    lost = []
    own = str(homes["serving"])
    unshared = [(paths.MACHINE_ENV, own), (paths.MACHINE_FOR_ENV, own)] if brk == "lease" else []
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(exclusive, "_beating", lambda lease_id: threading.Event()))
        stack.enter_context(mock.patch.object(exclusive.os, "kill", lambda pid, sig: lost.append(sig)))
        if brk == "lease":
            stack.enter_context(mock.patch.object(job_procs, "lease_lost", lambda environ=None: False))
        with _environ((paths.ENV_VAR, str(homes["eval"])), (paths.EVAL_HOME_ENV, None), *base):
            job = wq.add([sys.executable, "-c", "pass"], title="simulated drill job")
            conn = ms.connect()
            try:
                item_lease.take(conn, resources.GPU, f"job {job['id']}", job_id=int(job["id"]))
            finally:
                conn.close()
        with _environ((paths.ENV_VAR, str(homes["eval"])), (paths.EVAL_HOME_ENV, None), *base, (wq.JOB_ENV, str(job["id"]))):
            with exclusive._lease("eval", None, 0.01) as (_, _, lease, _):
                if brk == "lease":
                    conn = ms.connect()
                    try:
                        conn.execute("UPDATE meta SET value = '1' WHERE key LIKE ?", (exclusive.LOCKED + "%",))
                        conn.commit()
                    finally:
                        conn.close()
                with _environ((paths.ENV_VAR, str(homes["serving"])), (paths.EVAL_HOME_ENV, str(homes["eval"])), *base, *unshared):
                    conn = ms.connect()
                    try:
                        exclusive._reap(conn)
                    finally:
                        conn.close()
                if not exclusive._beat(lease):
                    exclusive._lost("its lease lapsed, was released or changed hands")
        flagged = frozenset()
        if lost:
            with _environ((paths.ENV_VAR, str(homes["eval"])), *base):
                flagged = job_procs._flags(job["id"])
    return (143 if lost else None), flagged


def simulate(out: Path, brk: str | None = None, seen: list | None = None) -> tuple[dict, dict]:
    """Run the whole check offline: a real drill on a fake machine, fake probe rows and homes, the same judge. (report, record)."""
    if brk is not None and brk not in BREAKS:
        raise ValueError(f"unknown break {brk!r}; the breaks are {', '.join(sorted(BREAKS))}")
    routes, loaded = _lane_models(Path(out), brk)
    machine = _Machine(brk)
    saved = (drill.FLOOD_WORKERS, drill.FLOOD_MAX)
    drill.FLOOD_WORKERS, drill.FLOOD_MAX = 1, 6
    try:
        with fake_gateway(routes, loaded, down=("decide",) if brk == "clients" else (), seen=seen, router=lambda: machine.loaded) as url:
            machine.gateway = url
            from evals import watch
            home = Path(out) / "simulated"
            home.mkdir(parents=True, exist_ok=True)
            eye = watch.Watch(outdir=home)
            progress = watch.Progress(home, eye, {}, 8, 0)
            progress.started = progress.at = START
            d = drill.Drill(home, 7, machine.host(), eye, progress)
            machine.drill = d
            rc = d.run()
    finally:
        drill.FLOOD_WORKERS, drill.FLOOD_MAX = saved
    if machine.blind:
        raise RuntimeError(f"the simulated drill wrote a progress file the real watchdog judges wrongly: {machine.blind}")
    rec = json.loads((d.out / drill.RECORD).read_text(encoding="utf-8"))
    now = float(rec["ended"]) + dv.AFTER_S + 1.0
    rows = _probe_rows(machine, now)
    wd = list(machine.watchdog)
    if brk == "unloads":
        wd.append({"at": START + 400, "criterion": "memory_critical", "subject": "model", "action": "unload", "dry_run": 0,
                   "outcome": "unloaded llamacpp served-a", "result": "acted", "job_id": None})
    serving_units = ["gateway", "interactive", "mcp", "tts", "watchdog"]
    homes = {"serving": {"want": serving_units, "loaded": serving_units},
             "eval": {"loaded": ["worker", "eval", "mlx", "watchdog"] + (["gateway"] if brk == "homes" else [])}}
    sims = _simulated_nodes(Path(out), brk)
    from harness import watchdog as dog
    mode = {dog.ACT_ENV: "1"}
    # The `gateway_watch` break leaves the serving watchdog without the owner's mode, as the real plist was. #2551.
    watching = {"eval": {**mode, dog.SPLIT_ENV: "1"}, "serving": {} if brk == "gateway_watch" else dict(mode)}
    lane_routes = _simulated_routes(Path(out), brk)
    stale = capacity.Reading(0, False, "capacity.json was written 700 s ago, past 600 s: serving has stopped writing it", 700.0)
    fresh = capacity.Reading(40 * 1024 ** 3, True, "40.0 GiB left over by serving, written 30 s ago", 30.0)
    lease = _simulated_lease(Path(out), brk)
    src = dv.Sources(probe_rows=lambda: rows, watchdog_rows=lambda a, b: [r for r in wd if a <= r["at"] <= b],
                     job=lambda i: _drill_job(home, rc, wd, lease) if i == 7 else None)
    facts = Facts(probe_rows=lambda: rows, active_lanes=lambda: list(LANES), capacity=lambda n: stale if brk == "capacity" else fresh,
                  homes=lambda: homes, sources=src, nodes=lambda: sims,
                  watchdogs=lambda: watching, routes=lambda: lane_routes)
    return judge(rec, facts, now), rec


def _drill_job(home: Path, rc: int, rows: list, lease: tuple = (None, frozenset())) -> dict:
    """The queue row of the drill job as the queue's own rules leave it after its exit: re-pended for contention or a lost lease, resumable, or failed. #2566, #2573, #2588."""
    from harness import contention, job_state as js, paused_jobs
    if lease[0] is not None:
        to, why = js.exit_move(lease[0], lease[1])
        return {"state": to, "reason": why}
    to, why = js.exit_move(rc, set(), contended=any(r["criterion"] == contention.CRITERION for r in rows))
    if why != js.CHECKPOINTED:
        return {"state": to, "reason": why}
    argv = ["uv", "run", "soh", "drill", "hostile", "--out", str(home)]
    if paused_jobs.resume_argv(None, {"argv": argv}) is None:
        return {"state": js.FAILED, "reason": js.NEEDS_OWNER}
    return {"state": js.PAUSED, "reason": js.MEMORY_PAUSE if any(r["criterion"] in paused_jobs.MEMORY_CAUSES for r in rows) else js.CHECKPOINTED}


def run_simulation(brk: str | None = None, out: str = "", say=print) -> tuple[dict, int]:
    """simulate() into `out` (a scratch directory that is removed unless given), saying each criterion."""
    with contextlib.ExitStack() as stack:
        where = Path(out) if out else Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="serving-accept-")))
        where.mkdir(parents=True, exist_ok=True)
        report, rec = simulate(where, brk)
    say(f"offline run on a simulated machine{f' with {brk!r} planted' if brk else ''}")
    for ln in lines(report, rec):
        say(ln)
    return report, 1 if report["overall"] == FAIL else 0


if __name__ == "__main__":
    from harness import env
    env.guard()
    if sys.argv[1:] == ["routes"]:
        print(json.dumps(routes_here()))
        raise SystemExit(0)
    raise SystemExit("usage: python -m harness.serving_accept routes")
