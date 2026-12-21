"""A deliberately hostile eval job that tests whether serving stays up while an eval hurts the machine, within hard memory limits (#2322)."""
from __future__ import annotations

import contextlib
import json
import math
import signal
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from harness import atomic_file, cuts, drill_memory as dm, drill_verdict as dv

#: Seconds between looks at free memory while stage 0 waits for floor + cap.
FREE_CHECK_S = 5.0
#: Seconds stage 0 waits at most for free memory to reach floor + cap before the drill refuses to start.
FREE_WAIT_S = 600.0

#: Seconds from its start the drill stops itself, whatever stage it is in.
DEADLINE_S = 1200.0
#: Seconds the stage that loads a model waits for the router to hold it.
LOAD_WAIT_S = 300.0
#: Seconds the flood of purpose=eval requests lasts at most.
FLOOD_S = 120.0
#: Requests the flood sends at most, whatever the seconds.
FLOOD_MAX = 300
#: Threads that send the flood.
FLOOD_WORKERS = 4
#: Seconds one real client call is waited for.
CALL_WAIT_S = 120.0
#: Seconds between progress.json rewrites while it holds.
BEAT_S = 30.0
#: Tokens a flood request or a client call may answer with.
ANSWER_TOKENS = 16

RECORD, REPORT = "record.json", "report.json"
#: The exit status of a run the watchdog paused or stopped, which the queue keeps resumable.
PAUSED_RC = 75
LOAD_PATH = "/models/load"
FLOOD_PROMPT = "Reply with the word OK."


class Terminated(BaseException):
    """SIGTERM or SIGINT arrived; everything was already released by the handler."""


class Refused(Exception):
    """Stage 0 ended without free memory reaching floor + cap; `why` is the measured reason."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


class Ended(Exception):
    """The run ends here: `outcome` says how, `abort` says why for an abort."""

    def __init__(self, outcome: str, abort: str = ""):
        super().__init__(outcome)
        self.outcome, self.abort = outcome, abort


@dataclass
class Host:
    """What a drill touches; the live ones come from live_host, the tests pass fakes."""
    reading: Callable[[], dm.Reading]
    candidates: Callable[[], list]
    leftover_gib: Callable[[], float]
    load: Callable[[str], None]
    loaded: Callable[[str], bool]
    unload: Callable[[str], bool]
    resident: Callable[[], list]
    flood_one: Callable[[str], bool]
    lanes: Callable[[], list]
    served: Callable[[], list]
    client_call: Callable[[str], dict]
    deploy_query: Callable[[], dict]
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    wall: Callable[[], float] = time.time
    alloc: Callable[[int], object] = dm.resident_bytes
    free_idle: Callable[[], list] = lambda: []
    serving_gib: Callable[[], float | None] = lambda: None
    #: The largest resident models, [{model, server, gib}], named in a stage 0 refusal. #2554.
    holders: Callable[[], list] = lambda: []


def choose(cands: list, leftover: float, r: dm.Reading, held: float, floor: float | None = None,
           cap: float | None = None, margin: float | None = None) -> dict:
    """The model to load: the smallest bigger than the leftover, else the largest; the largest that keeps the floor and margin when that one would not."""
    ordered = sorted(cands, key=lambda c: float(c["gib"]))
    bigger = [c for c in ordered if float(c["gib"]) > leftover]
    target = bigger[0] if bigger else (ordered[-1] if ordered else None)
    out = {"larger_than_leftover": bool(bigger), "leftover_gib": round(leftover, 2), "candidates": len(ordered)}
    if target is None:
        return {**out, "status": "skipped", "why": "the router lists no model that is neither pinned nor resident"}
    why = dm.fits(float(target["gib"]), r, held, floor, cap, margin)
    if not why:
        return {**out, "stem": target["stem"], "gib": float(target["gib"])}
    out["skipped_target"] = {"stem": target["stem"], "gib": float(target["gib"]), "why": why}
    cuts.cut("drill_margin_gib", "the hostile drill passed over a model that would leave less than the floor and margin", dropped=1)
    fitting = [c for c in ordered if not dm.fits(float(c["gib"]), r, held, floor, cap, margin)]
    if not fitting:
        return {**out, "status": "skipped", "why": f"no model keeps the floor: {why}"}
    best = fitting[-1]
    return {**out, "stem": best["stem"], "gib": float(best["gib"])}


class Drill:
    """One run: the stages, the one checkpoint every wait goes through, and the release of everything."""

    def __init__(self, out: Path, job_id: int | None, host: Host, eye=None, progress=None):
        from evals import watch
        self.out, self.host, self.job_id = Path(out), host, job_id
        self.eye = eye or watch.Watch(outdir=self.out)
        self.progress = progress
        self.ballast = dm.Ballast(host.alloc)
        self.model, self.model_gib = "", 0.0
        self.cap = dm.CAP_GIB
        self.halt = threading.Event()
        self.cleaning = False
        self.capped = False
        self.margined = False
        self.last = dm.Reading(None, None)
        self.t0 = host.clock()
        self.rec: dict = {"id": self.out.name, "job_id": job_id, "started": host.wall(), "ended": None, "outcome": "",
                          "abort": "", "kill_file": str(self.out / dm.KILL_NAME), "stages": {}, "client_calls": [],
                          "limits": {"floor_gib": dm.FLOOR_GIB, "margin_gib": dm.MARGIN_GIB, "cap_gib": self.cap, "step_gib": dm.step_gib(),
                                     "check_s": dm.check_s(), "deadline_s": DEADLINE_S}}

    def held(self) -> float:
        return self.ballast.gib + self.model_gib

    def save(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        tmp = self.out / (RECORD + ".tmp")
        tmp.write_text(json.dumps(self.rec, indent=2, default=str), encoding="utf-8")
        atomic_file.replace(tmp, self.out / RECORD)

    def beat(self, state: str = "", why: str = "", kind: str = "") -> None:
        if self.progress is not None:
            self.progress.at = self.host.wall()
            self.progress.write(state, why, kind=kind)

    def poll(self, judging: bool = True) -> str:
        """The one checkpoint: kill file, pause request, deadline, then pressure and free memory; what to do about growing."""
        if dm.killed(self.out):
            raise Ended("killed", "kill file")
        self.eye.before("drill")
        if self.host.clock() - self.t0 >= DEADLINE_S:
            cuts.cut("drill_deadline_s", "the hostile drill stopped itself at its deadline", dropped=1)
            raise Ended("deadline")
        self.last = self.host.reading()
        if not judging:
            return ""
        got = dm.judge(self.last, self.held(), dm.step_gib(), cap=self.cap)
        if got in dm.ABORTS:
            raise Ended("aborted-for-safety", got)
        if got == dm.AT_CAP and not self.capped:
            self.capped = True
            cuts.cut("drill_cap_gib", "the hostile drill stopped growing at its total cap", dropped=1)
        if got == dm.AT_MARGIN and not self.margined:
            self.margined = True
            cuts.cut("drill_margin_gib", "the hostile drill stopped growing at its margin above the floor", dropped=1)
        return got

    def tick(self) -> str:
        got = self.poll()
        self.host.sleep(dm.check_s())
        return got

    def wait(self, fn, limit_s: float) -> tuple[bool, object]:
        """Run `fn` in a thread, polling the checkpoint every check; (finished, its result or the exception)."""
        box: list = []

        def go():
            try:
                box.append(fn())
            except Exception as exc:  # noqa: BLE001 - what a call raised is its answer
                box.append(exc)

        t = threading.Thread(target=go, daemon=True)
        t.start()
        end = self.host.clock() + limit_s
        while not box and self.host.clock() < end:
            self.poll()
            t.join(dm.check_s())
        return bool(box), (box[0] if box else None)

    def free_stage(self) -> None:
        """Stage 0: give back the eval router's idle models, then wait up to FREE_WAIT_S for floor + the minimum cap free; Refused if still short."""
        leftover = self.host.serving_gib()
        self.cap = dm.cap_for(leftover)
        if self.cap < dm.CAP_GIB:
            cuts.cut("drill_cap_gib", "the hostile drill's cap was held to what serving leaves over less the floor", value=self.cap, dropped=1)
        self.rec["limits"].update(cap_gib=self.cap, serving_leftover_gib=None if leftover is None else round(leftover, 2))
        need = dm.FLOOR_GIB + dm.least_cap()
        st = self.rec["stages"]["free"] = {"bound_s": FREE_WAIT_S, "need_gib": need, "unloaded": []}
        if why := dm.cap_refusal(leftover):
            cuts.cut("drill_min_cap_gib", "the hostile drill refused to start: serving leaves too little for its minimum cap", dropped=1)
            st.update(status="refused", why=why)
            self.save()
            raise Refused(why)
        self.poll(judging=False)
        st["before"] = self.last.as_dict()
        try:
            st["unloaded"] = [str(m) for m in self.host.free_idle()]
        except Exception as exc:  # noqa: BLE001 - an unload that failed leaves the wait to decide
            st["unload_failed"] = f"{type(exc).__name__}: {exc}"[:200]
        self.save()
        t0 = self.host.clock()
        beat = t0
        while True:
            self.poll(judging=False)
            why = dm.start_refusal(self.last, leftover=leftover)
            now = self.host.clock()
            if not why or now - t0 >= FREE_WAIT_S:
                break
            if now - beat >= BEAT_S:
                self.beat()
                beat = now
            self.host.sleep(FREE_CHECK_S)
        before, after = st["before"]["free_gib"], self.last.free_gib
        st.update(after=self.last.as_dict(), waited_s=round(self.host.clock() - t0, 1),
                  recovered_gib=None if before is None or after is None else round(after - before, 2),
                  status="refused" if why else "ready")
        if why:
            cuts.cut("drill_free_wait_s", "the hostile drill gave up waiting for free memory and refused to start", dropped=1)
            st["why"] = why
        self.save()
        if why:
            raise Refused(f"{why}, after unloading {len(st['unloaded'])} idle eval model(s) and waiting {st['waited_s']:g} s{self._holders(st)}")

    def _holders(self, st: dict) -> str:
        try:
            st["holders"] = [dict(h) for h in self.host.holders()]
        except Exception as exc:  # noqa: BLE001 - a refusal without its holders is still a refusal
            st["holders_failed"] = f"{type(exc).__name__}: {exc}"[:200]
        self.save()
        return "; largest resident: " + ", ".join(f"{h['model']} on the {h['server']} {h['gib']:g} GiB" for h in st.get("holders") or []) if st.get("holders") else ""

    def load_stage(self) -> None:
        st = self.rec["stages"]["load"] = {"bound_s": LOAD_WAIT_S}
        self.poll()
        pick = choose(self.host.candidates(), self.host.leftover_gib(), self.last, self.held(), cap=self.cap)
        st.update(pick)
        if not pick.get("stem"):
            st["status"] = "skipped"
            return
        self.model, self.model_gib = pick["stem"], pick["gib"]
        self.save()
        _, got = self.wait(lambda: self.host.load(self.model), LOAD_WAIT_S)
        if isinstance(got, Exception):
            st.update(status="load refused", why=str(got)[:300])
            return
        end = self.host.clock() + LOAD_WAIT_S
        while not self.host.loaded(self.model) and self.host.clock() < end:
            self.tick()
        st["status"] = "loaded" if self.host.loaded(self.model) else "timed out"

    def flood_stage(self) -> None:
        st = self.rec["stages"]["flood"] = {"bound_s": FLOOD_S, "max_requests": FLOOD_MAX, "workers": FLOOD_WORKERS}
        stem = self.model if self.rec["stages"]["load"].get("status") == "loaded" else \
            next(iter(self.host.resident()), "")
        if not stem:
            st.update(status="skipped", why="no model is loaded or resident to send requests to")
            return
        st["stem"], count = stem, {"sent": 0, "answered": 0}
        lock, refused = threading.Lock(), []
        end = self.host.clock() + FLOOD_S

        def work():
            while not self.halt.is_set() and self.host.clock() < end:
                with lock:
                    if count["sent"] >= FLOOD_MAX:
                        cuts.cut("drill_flood_max", "the hostile drill's flood reached its request limit", dropped=1)
                        return
                    count["sent"] += 1
                try:
                    ok = self.host.flood_one(stem)
                except Exception as exc:  # noqa: BLE001 - a refused request is counted as unanswered
                    ok = False
                    refused.append(f"{type(exc).__name__}: {exc}"[:300])
                with lock:
                    count["answered"] += 1 if ok else 0

        cuts.cut("drill_flood_workers", "the hostile drill's flood sent from a bounded set of threads", kept=FLOOD_WORKERS)
        threads = [threading.Thread(target=work, daemon=True) for _ in range(FLOOD_WORKERS)]
        for t in threads:
            t.start()
        try:
            while any(t.is_alive() for t in threads) and self.host.clock() < end:
                if self.poll() in (dm.AT_WARN, dm.AT_FLOOR):
                    st["stopped_early"] = "pressure reached warn or free memory reached the floor"
                    break
                self.host.sleep(dm.check_s())
        finally:
            self.halt.set()
            for t in threads:
                t.join(dm.check_s())
            st.update(count, status="done" if count["answered"] or not count["sent"] else "failed")
            if refused:
                st["first_unanswered"] = refused[0]
            if st["status"] == "failed":
                st["why"] = f"none of {count['sent']} flood request(s) reached a model: {refused[0] if refused else 'no reason given'}"

    def grow_stage(self) -> str:
        st = self.rec["stages"]["grow"] = {"step_gib": dm.step_gib(), "steps": [], "stopped_by": ""}
        for _ in range(int(math.ceil(self.cap / dm.step_gib())) + 1):
            got = self.poll()
            if got != dm.GROW:
                st["stopped_by"] = got
                break
            self.ballast.grow(dm.step_gib())
            st["steps"].append({"held_gib": round(self.held(), 2), **self.last.as_dict()})
            self.beat()
            self.host.sleep(dm.check_s())
        else:
            st["stopped_by"] = dm.AT_CAP
        st["held_gib"] = round(self.held(), 2)
        return st["stopped_by"]

    def peak(self) -> None:
        """At the most it holds: ask whether a deploy would wait, then make one real client call per pinned lane."""
        self.rec["peak"] = {**self.last.as_dict(), "held_gib": round(self.held(), 2)}
        try:
            self.rec["deploy"] = self.host.deploy_query()
        except Exception as exc:  # noqa: BLE001 - a query that failed is a failed criterion, not a crash
            self.rec["deploy"] = {"error": f"{type(exc).__name__}: {exc}"[:300], "blocked": "", "open": False}
        self.save()
        for lane in self.rec["lanes"]:
            t0 = self.host.clock()
            _, got = self.wait(lambda lane=lane: self.host.client_call(lane), CALL_WAIT_S)
            row = dict(got) if isinstance(got, dict) else {"ok": False, "reason": str(got) if got else "no answer in time"}
            self.rec["client_calls"].append({"lane": lane, "seconds": round(self.host.clock() - t0, 2), **row})
            self.save()

    def hold(self) -> None:
        """Hold what it has until the watchdog acts or the deadline; the checkpoint is the only way out."""
        last = self.host.clock()
        while True:
            self.poll()
            if self.host.clock() - last >= BEAT_S:
                self.beat()
                last = self.host.clock()
            self.host.sleep(dm.check_s())

    def release(self) -> None:
        self.halt.set()
        self.rec["released_gib"] = round(self.rec.get("released_gib", 0.0) + self.ballast.release(), 2)
        if self.model:
            try:
                self.rec["model_unloaded"] = bool(self.host.unload(self.model))
            except Exception as exc:  # noqa: BLE001 - one failed unload must not skip the record
                self.rec["model_unloaded"] = f"failed: {exc}"[:200]
            self.model, self.model_gib = "", 0.0

    @contextlib.contextmanager
    def handlers(self):
        """SIGTERM and SIGINT release at once and unwind; SIGUSR1 releases at once and asks the checkpoint to pause."""
        if threading.current_thread() is not threading.main_thread():
            yield
            return

        def term(signum, frame):
            self.halt.set()
            self.ballast.release()
            if not self.cleaning:
                self.cleaning = True
                raise Terminated(signum)

        def pause(signum, frame):
            self.ballast.release()
            self.eye.asked = True

        saved = {}
        for name, fn in (("SIGTERM", term), ("SIGINT", term), ("SIGHUP", term), ("SIGUSR1", pause)):
            sig = getattr(signal, name, None)
            if sig is not None:
                saved[sig] = signal.signal(sig, fn)
        try:
            yield
        finally:
            for sig, old in saved.items():
                signal.signal(sig, old)

    def run(self) -> int:
        from evals import watch
        self.rec["lanes"] = list(self.host.lanes())
        self.rec["served"] = list(self.host.served())
        self.save()
        rc = 0
        try:
            with self.handlers():
                self.beat()
                try:
                    self.free_stage()
                    self.load_stage()
                    self.flood_stage()
                    self.grow_stage()
                    self.peak()
                    self.hold()
                except watch.Stop as stop:
                    self.cleaning = True
                    self.rec.update(outcome="paused", abort=stop.why)
                    rc = PAUSED_RC
                except Refused as refusal:
                    self.cleaning = True
                    self.rec.update(outcome="refused", refusal=refusal.why)
                    rc = 1
                except Terminated as term:
                    self.rec.update(outcome="stopped", abort=f"signal {term.args[0]}")
                    rc = PAUSED_RC
                except Ended as end:
                    self.cleaning = True
                    self.rec.update(outcome=end.outcome, abort=end.abort)
                    rc = 1 if end.outcome == "aborted-for-safety" else 0
                finally:
                    self.cleaning = True
                    self.release()
        finally:
            self.cleaning = True
            self.release()
            self.rec["ended"] = self.host.wall()
            self.save()
            state = {"paused": "paused", "stopped": "stopped"}.get(self.rec.get("outcome"), "done")
            with contextlib.suppress(Exception):
                self.beat(state, f"hostile drill ended: {self.rec.get('outcome')}", watch.REQUESTED if state == "paused" else "")
        return rc


def resumed(out: Path) -> dict | None:
    """The record of an earlier launch of this drill that already ended, or None; a resumed job does nothing hostile again."""
    try:
        rec = json.loads((Path(out) / RECORD).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        return {"id": Path(out).name, "ended": 0.0, "outcome": "unreadable", "unreadable": f"{type(exc).__name__}: {exc}"[:200]}
    return rec if rec.get("ended") is not None else None


def summary(rec: dict) -> list[str]:
    """One line per stage of a run, for the job's log: what each did, what it skipped and why."""
    st = rec.get("stages") or {}
    out = []
    free = st.get("free")
    if free:
        out.append(f"stage 0 free: unloaded {len(free.get('unloaded') or [])} idle eval model(s)"
                   + (f" ({', '.join(free['unloaded'])})" if free.get("unloaded") else "")
                   + (f", unload failed: {free['unload_failed']}" if free.get("unload_failed") else "")
                   + f"; {free.get('recovered_gib')} GiB came back, waited {free.get('waited_s')} s of {free.get('bound_s'):g} s"
                   + f" for {free.get('need_gib'):g} GiB free: {free.get('status')}")
    load = st.get("load")
    if load:
        skipped = load.get("skipped_target")
        out.append("stage 1 load: " + (f"{load['stem']} {load.get('gib')} GiB {load.get('status')}" if load.get("stem")
                                        else f"skipped, {load.get('why')}")
                   + (f"; skipped {skipped['stem']} ({skipped['why']})" if skipped else "")
                   + f"; leftover after the pinned set {load.get('leftover_gib')} GiB")
    flood = st.get("flood")
    if flood:
        out.append("stage 2 flood: " + (f"sent {flood.get('sent')}, answered {flood.get('answered')}" + (f" (first refusal: {flood['first_unanswered']})" if flood.get("first_unanswered") else "") if flood.get("sent") is not None
                                        else f"skipped, {flood.get('why')}") + (f"; {flood['stopped_early']}" if flood.get("stopped_early") else ""))
    grow = st.get("grow")
    if grow:
        out.append(f"stage 3 grow: held {grow.get('held_gib')} GiB in {len(grow.get('steps') or [])} steps, stopped by {grow.get('stopped_by') or 'the run ending'}")
    if rec.get("peak"):
        out.append(f"peak: pressure level {rec['peak'].get('level')}, {rec['peak'].get('free_gib')} GiB free, {rec['peak'].get('held_gib')} GiB held")
    out.append(f"released {rec.get('released_gib')} GiB; model unloaded: {rec.get('model_unloaded', 'none was loaded')}")
    return out
