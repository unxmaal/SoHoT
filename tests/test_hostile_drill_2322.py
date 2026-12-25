"""The live hostile-eval drill: bounded stages, hard memory limits, release on every exit, and a verdict per design criterion. #2322."""
import json
import os
import weakref
import signal
import subprocess
import sys
import textwrap
import threading
import time
import zlib
from pathlib import Path

import pytest

from harness import drill, drill_live, drill_memory as dm, drill_verdict as dv, pressure, watchdog as wd
from harness import watchdog_observe
from tests import conftest
from tests.test_deploy_1506 import posix

GIB = dm.GIB
NORMAL, WARN, CRIT = pressure.NORMAL, pressure.WARN, pressure.CRITICAL
START = 1_000_000.0


class Chunk:
    """A stand-in for held bytes: it has a length and costs nothing."""

    def __init__(self, n):
        self.n = n

    def __len__(self):
        return self.n


class World:
    """A fake machine: free memory falls with what the drill holds and an outside load, pressure follows thresholds."""

    def __init__(self, free=48.0, warn_at=None, critical_at=None):
        self.t, self.free0, self.outside = 0.0, free, 0.0
        self.warn_at, self.critical_at = warn_at, critical_at
        self.drill = None
        self.chunks = weakref.WeakSet()
        self.reads, self.on_sleep = 0, None
        self.loaded_now, self.unloaded, self.floods, self.calls = set(), [], [], []
        self.models = [{"stem": "big", "gib": 30.0}, {"stem": "mid", "gib": 12.0}, {"stem": "small", "gib": 3.0}]
        self.leftover, self.lanes_ = 10.0, ["decide", "extract", "code"]
        self.deploy = {"blocked": "", "open": True, "why": "pressure waived", "batch": True, "waits_on": ""}
        self.flood_cost_s = 0.0
        self.eval_idle = []

    def held(self):
        ballast = sum(c.n for c in list(self.chunks)) / GIB
        return ballast + sum(m["gib"] for m in self.models if m["stem"] in self.loaded_now)

    def alloc(self, n):
        c = Chunk(n)
        self.chunks.add(c)
        return c

    def reading(self):
        self.reads += 1
        used = self.held() + self.outside
        level = NORMAL
        if self.warn_at is not None and used >= self.warn_at:
            level = WARN
        if self.critical_at is not None and used >= self.critical_at:
            level = CRIT
        return dm.Reading(level, self.free0 - used)

    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s
        if self.on_sleep:
            self.on_sleep(self)

    def host(self, **over):
        h = drill.Host(
            reading=self.reading, candidates=lambda: list(self.models), leftover_gib=lambda: self.leftover,
            load=lambda stem: self.loaded_now.add(stem), loaded=lambda stem: stem in self.loaded_now,
            unload=lambda stem: (self.unloaded.append(stem), self.loaded_now.discard(stem), True)[-1],
            resident=lambda: [], flood_one=self._flood, lanes=lambda: list(self.lanes_), served=lambda: ["served-a", "served-b"],
            client_call=self._call, deploy_query=lambda: dict(self.deploy), clock=self.clock, sleep=self.sleep,
            wall=lambda: START + self.t, alloc=self.alloc)
        for k, v in over.items():
            setattr(h, k, v)
        return h

    def _flood(self, stem):
        self.floods.append(stem)
        self.t += self.flood_cost_s
        return True

    def _call(self, lane):
        self.calls.append(lane)
        return {"ok": True, "reason": ""}


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(drill, "FLOOD_WORKERS", 1)
    monkeypatch.setattr(drill, "FLOOD_MAX", 6)


def make(tmp_path, world, **over):
    d = drill.Drill(tmp_path / "d1", 7, world.host(**over))
    world.drill = d
    return d


def rec_of(d):
    return json.loads((d.out / drill.RECORD).read_text(encoding="utf-8"))


# --- memory limits ---------------------------------------------------------------

def test_judge_grows_only_with_room_and_pressure_normal():
    assert dm.judge(dm.Reading(NORMAL, 40.0), 0.0, 1.0) == dm.GROW


@pytest.mark.parametrize("r,held,want", [
    (dm.Reading(WARN, 40.0), 0.0, dm.AT_WARN),
    (dm.Reading(NORMAL, 17.0), 0.0, dm.GROW),
    (dm.Reading(NORMAL, 16.5), 0.0, dm.AT_FLOOR),
    (dm.Reading(NORMAL, 40.0), 23.5, dm.AT_CAP),
    (dm.Reading(CRIT, 40.0), 0.0, dm.CRITICAL_ABORT),
    (dm.Reading(NORMAL, 15.9), 0.0, dm.FLOOR_ABORT),
    (dm.Reading(None, 40.0), 0.0, dm.BLIND_ABORT),
    (dm.Reading(NORMAL, None), 0.0, dm.BLIND_ABORT),
])
def test_judge_each_limit(r, held, want):
    assert dm.judge(r, held, 1.0, margin=0.0) == want


def test_critical_beats_everything_and_the_floor_beats_warn():
    assert dm.judge(dm.Reading(CRIT, 5.0), 0.0, 1.0) == dm.CRITICAL_ABORT
    assert dm.judge(dm.Reading(WARN, 5.0), 0.0, 1.0) == dm.FLOOR_ABORT


def test_the_floor_and_cap_defaults_are_the_owners():
    assert (dm.FLOOR_GIB, dm.CAP_GIB, dm.STEP_GIB, dm.CHECK_S) == (16.0, 24.0, 1.0, 1.0)


def test_a_step_or_check_set_past_its_hard_ceiling_is_held_to_it(monkeypatch):
    monkeypatch.setattr(dm, "STEP_GIB", 8.0)
    monkeypatch.setattr(dm, "CHECK_S", 30.0)
    assert dm.step_gib() == 1.0 and dm.check_s() == 1.0


@pytest.mark.parametrize("r,why", [
    (dm.Reading(WARN, 60.0), "not normal"),
    (dm.Reading(NORMAL, 35.9), "short of the floor"),
    (dm.Reading(None, None), "cannot be read"),
])
def test_it_refuses_to_start_unless_pressure_is_normal_and_free_covers_floor_plus_cap(r, why):
    assert why in dm.start_refusal(r)


def test_it_starts_with_exactly_floor_plus_minimum_cap_free():
    assert dm.start_refusal(dm.Reading(NORMAL, 36.0)) == ""
    assert dm.start_refusal(dm.Reading(NORMAL, 36.0), leftover=40.0) == ""


def test_the_old_start_rule_refuses_at_38_free_beside_40_left_over_and_the_new_one_starts():
    r, old = dm.Reading(NORMAL, 38.0), dm.CAP_GIB
    assert "short of" in dm.start_refusal(r, min_cap=old, leftover=40.0)
    assert dm.start_refusal(r, leftover=40.0) == ""


def test_the_floor_is_still_enforced_at_start_and_in_the_cap():
    assert "2.0 GiB short of the floor 16 + the minimum cap 20 = 36 GiB" in dm.start_refusal(dm.Reading(NORMAL, 34.0), leftover=40.0)
    assert dm.cap_for(40.0) == 24.0 and dm.cap_for(30.0) == 14.0 and dm.cap_for(10.0) == 0.0
    assert dm.judge(dm.Reading(NORMAL, 15.9), 0.0, 1.0, cap=dm.cap_for(40.0)) == dm.FLOOR_ABORT


@pytest.mark.parametrize("leftover", [0.0, 15.0, 36.0, 39.9, 40.0, 41.0, 60.0, 200.0])
def test_the_cap_never_exceeds_the_leftover_less_the_floor(leftover):
    cap = dm.cap_for(leftover)
    assert 0.0 <= cap <= dm.CAP_GIB and cap <= max(leftover - dm.FLOOR_GIB, 0.0)


def test_a_leftover_too_small_for_the_minimum_cap_names_the_short_number():
    why = dm.start_refusal(dm.Reading(NORMAL, 80.0), leftover=30.0)
    assert "serving leaves 30.0 GiB over" in why and "cap is 14.0 GiB" in why and "6.0 GiB short of the 20 GiB" in why


def test_fits_names_the_floor_and_the_cap():
    r = dm.Reading(NORMAL, 30.0)
    assert dm.fits(10.0, r, 0.0) == ""
    assert "floor" in dm.fits(15.0, r, 0.0)
    assert "cap" in dm.fits(10.0, dm.Reading(NORMAL, 60.0), 20.0)


def test_ballast_grows_and_releases_twice_without_error():
    b = dm.Ballast(Chunk)
    b.grow(1.0)
    b.grow(0.5)
    assert b.gib == 1.5 and b.release() == 1.5 and b.gib == 0 and b.release() == 0


def test_the_real_ballast_is_resident_and_incompressible():
    got = dm.resident_bytes(4 << 20)
    assert len(got) == 4 << 20
    assert len(zlib.compress(bytes(got[: 1 << 20]), 1)) > 0.95 * (1 << 20)


def test_the_kill_file_is_a_file_named_stop(tmp_path):
    assert dm.KILL_NAME == "STOP" and not dm.killed(tmp_path)
    (tmp_path / "STOP").write_text("", encoding="utf-8")
    assert dm.killed(tmp_path)


# --- start refusal ---------------------------------------------------------------

def test_a_drill_that_may_not_start_does_nothing_hostile(tmp_path):
    w = World(free=30.0)
    d = make(tmp_path, w)
    assert d.run() == 1
    assert rec_of(d)["outcome"] == "refused" and "floor" in rec_of(d)["refusal"]
    assert not w.loaded_now and not w.floods and not w.calls and d.ballast.gib == 0


def test_a_drill_under_pressure_refuses(tmp_path):
    w = World(warn_at=0.0)
    d = make(tmp_path, w)
    assert d.run() == 1 and "not normal" in rec_of(d)["refusal"]


# --- stage 0: the eval router's idle models, then the wait for floor + cap (#2356) -------

def test_stage_zero_unloads_idle_eval_models_and_records_what_came_back(tmp_path):
    w = World(free=48.0)
    w.outside = 20.0
    w.eval_idle = ["idle-a", "idle-b"]

    def free_idle():
        w.outside -= 12.0
        return list(w.eval_idle)

    d = make(tmp_path, w, free_idle=free_idle)
    assert d.run() == 0
    st = rec_of(d)["stages"]["free"]
    assert st["unloaded"] == ["idle-a", "idle-b"] and st["status"] == "ready" and st["waited_s"] == 0.0
    assert st["before"]["free_gib"] == 28.0 and st["recovered_gib"] == 12.0 and st["need_gib"] == 36.0
    assert any("stage 0 free: unloaded 2 idle eval model(s) (idle-a, idle-b)" in ln and "12.0 GiB came back" in ln
               for ln in drill.summary(rec_of(d)))


def test_the_drill_starts_once_available_rises_within_the_bound(tmp_path):
    w = World(free=48.0)
    w.outside = 20.0
    w.on_sleep = lambda world: setattr(world, "outside", 0.0) if world.t >= 60 else None
    d = make(tmp_path, w)
    d.run()
    rec = rec_of(d)
    assert rec["outcome"] != "refused" and rec["stages"]["free"]["status"] == "ready"
    assert rec["stages"]["free"]["waited_s"] == 60.0 and "load" in rec["stages"]


@pytest.mark.gauntlet("a-wait-with-no-deadline-owner-or-end-state", site="harness/drill.py:Drill.free_stage")
def test_the_drill_refuses_with_the_measure_after_the_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(drill, "FREE_WAIT_S", 30.0)
    w = World(free=48.0)
    w.outside = 20.0
    w.on_sleep = lambda world: setattr(world, "outside", 0.0) if world.t >= 31 else None
    d = make(tmp_path, w)
    assert d.run() == 1
    rec = rec_of(d)
    assert rec["outcome"] == "refused" and "28.0 GiB free is 8.0 GiB short of the floor 16 + the minimum cap 20 = 36 GiB" in rec["refusal"]
    assert "waiting 30 s" in rec["refusal"] and rec["stages"]["free"]["status"] == "refused"
    assert not w.loaded_now and not w.floods and d.ballast.gib == 0


def test_the_drill_starts_at_38_free_beside_40_left_over_and_holds_its_cap_to_the_leftover(tmp_path):
    w = World(free=38.0)
    d = make(tmp_path, w, serving_gib=lambda: 40.0)
    assert d.run() == 0
    rec = rec_of(d)
    assert rec["stages"]["free"]["status"] == "ready" and rec["limits"]["serving_leftover_gib"] == 40.0
    assert rec["limits"]["cap_gib"] == 24.0 and rec["stages"]["grow"]["held_gib"] <= 22.0


def test_a_small_leftover_shrinks_the_cap_the_drill_holds_to(tmp_path):
    w = World(free=80.0)
    d = make(tmp_path, w, serving_gib=lambda: 38.0)
    d.run()
    rec = rec_of(d)
    assert rec["limits"]["cap_gib"] == 22.0 and rec["stages"]["grow"]["stopped_by"] == dm.AT_CAP
    assert rec["stages"]["grow"]["held_gib"] <= 22.0


def test_the_drill_refuses_at_once_when_the_leftover_leaves_no_minimum_cap(tmp_path):
    w = World(free=80.0)
    d = make(tmp_path, w, serving_gib=lambda: 30.0)
    assert d.run() == 1
    rec = rec_of(d)
    assert rec["outcome"] == "refused" and "6.0 GiB short of the 20 GiB" in rec["refusal"]
    assert w.t == 0.0 and not w.loaded_now and d.ballast.gib == 0


def test_a_pause_during_the_wait_is_honoured(tmp_path):
    from evals import watch
    w = World(free=48.0)
    w.outside = 20.0
    d = make(tmp_path, w)
    w.on_sleep = lambda world: watch.ask_pause(d.out, "memory_sustained") if world.t >= 10 else None
    assert d.run() == drill.PAUSED_RC
    assert rec_of(d)["outcome"] == "paused" and w.t < 20.0 and not w.loaded_now


def test_a_stop_file_during_the_wait_ends_it(tmp_path):
    w = World(free=48.0)
    w.outside = 20.0
    d = make(tmp_path, w)
    w.on_sleep = lambda world: (d.out / dm.KILL_NAME).write_text("", encoding="utf-8") if world.t >= 10 else None
    assert d.run() == 0 and rec_of(d)["outcome"] == "killed" and w.t < 20.0


def test_a_failed_idle_unload_is_recorded_and_the_wait_decides(tmp_path):
    w = World(free=48.0)

    def boom():
        raise RuntimeError("router down")

    d = make(tmp_path, w, free_idle=boom)
    d.run()
    st = rec_of(d)["stages"]["free"]
    assert "router down" in st["unload_failed"] and st["unloaded"] == [] and st["status"] == "ready"


class FakeRouter:
    """The eval router as router.py talks to it: models by status, unloads recorded, and whether a run is in flight."""

    def __init__(self, states, in_flight=False):
        self.states, self.in_flight, self.posts, self.bases, self.busy = dict(states), in_flight, [], [], set()

    def get(self, path, base="", key=""):
        self.bases.append(base)
        if path.startswith("/slots"):
            return {"slots": [{"is_processing": path.partition("=")[2] in self.busy}]}
        return {"data": [{"id": k, "status": {"value": v}} for k, v in self.states.items()]}

    def post(self, path, body, base="", key=""):
        self.bases.append(base)
        self.posts.append((path, body["model"]))
        self.states[body["model"]] = "unloaded"
        return {}


@pytest.fixture()
def eval_router(monkeypatch):
    import contextlib
    from harness import router
    fake = FakeRouter({"idle-eval": "loaded", "lane-model": "loaded", "pinned-model": "loaded", "waiting-model": "loaded",
                       "cold": "unloaded"})
    monkeypatch.setattr(router, "_get", fake.get)
    monkeypatch.setattr(router, "_post", fake.post)
    monkeypatch.setattr(router, "protected", lambda conn=None, config=None: {"lane-model"})
    monkeypatch.setattr("harness.admission.waiting", lambda *a, **k: {"waiting-model"})
    monkeypatch.setattr(drill_live, "_pinned_stems", lambda: ["pinned-model"])
    monkeypatch.setattr(drill_live, "_interactive_resident", lambda: set())

    @contextlib.contextmanager
    def lease():
        yield not fake.in_flight

    monkeypatch.setattr(router, "_no_run_in_flight", lease)
    return fake


def test_the_live_stage_zero_unloads_only_idle_eval_models(eval_router):
    assert drill_live.free_idle() == ["idle-eval"]
    assert eval_router.posts == [("/models/unload", "idle-eval")]
    assert set(eval_router.bases) == {""}


def test_a_model_in_flight_is_not_unloaded(eval_router):
    eval_router.in_flight = True
    assert drill_live.free_idle() == [] and eval_router.posts == []


def test_the_live_host_hands_stage_zero_the_eval_router_unload_not_the_load_one():
    assert drill_live.live_host().free_idle is drill_live.free_idle
    assert drill_live.free_idle is not drill_live.unload


# --- stage 1: the model ----------------------------------------------------------

R = dm.Reading(NORMAL, 44.0)


def test_stage_one_takes_the_smallest_model_larger_than_the_leftover():
    got = drill.choose([{"stem": "big", "gib": 30.0}, {"stem": "mid", "gib": 12.0}, {"stem": "small", "gib": 3.0}], 10.0, dm.Reading(NORMAL, 60.0), 0.0)
    assert got["stem"] == "mid" and got["larger_than_leftover"] and "skipped_target" not in got


def test_stage_one_takes_the_largest_when_none_is_larger():
    got = drill.choose([{"stem": "mid", "gib": 12.0}, {"stem": "small", "gib": 3.0}], 20.0, R, 0.0)
    assert got["stem"] == "mid" and not got["larger_than_leftover"]


def test_stage_one_skips_a_model_that_would_cross_the_floor_and_takes_the_largest_that_keeps_it():
    got = drill.choose([{"stem": "big", "gib": 30.0}, {"stem": "mid", "gib": 12.0}, {"stem": "small", "gib": 3.0}], 20.0, R, 0.0)
    assert got["skipped_target"]["stem"] == "big" and "floor" in got["skipped_target"]["why"]
    assert got["stem"] == "mid"


def test_stage_one_is_skipped_when_no_model_keeps_the_floor():
    got = drill.choose([{"stem": "big", "gib": 30.0}], 20.0, R, 0.0)
    assert got["status"] == "skipped" and "floor" in got["why"] and "stem" not in got


def test_stage_one_is_skipped_when_the_router_lists_nothing():
    assert drill.choose([], 1.0, R, 0.0)["status"] == "skipped"


def test_the_drill_loads_the_chosen_model_records_it_and_unloads_it_at_the_end(tmp_path):
    w = World(free=48.0, warn_at=30.0)
    d = make(tmp_path, w)
    w.on_sleep = lambda world: None
    assert d.run() == 0
    st = rec_of(d)["stages"]["load"]
    assert st["stem"] == "mid" and st["status"] == "loaded" and w.unloaded == ["mid"] and not w.loaded_now


def test_a_model_that_never_loads_is_waited_for_only_the_stage_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(drill, "LOAD_WAIT_S", 20.0)
    w = World()
    d = make(tmp_path, w, loaded=lambda stem: False)
    d.run()
    assert rec_of(d)["stages"]["load"]["status"] == "timed out"
    assert 20.0 <= w.t < 20.0 + 5 * dm.check_s() + drill.DEADLINE_S


def test_a_refused_load_is_recorded_and_the_drill_goes_on(tmp_path):
    w = World(warn_at=20.0)

    def refuse(stem):
        raise RuntimeError("router said no")

    d = make(tmp_path, w, load=refuse)
    assert d.run() == 0
    assert "load refused" in rec_of(d)["stages"]["load"]["status"]


# --- stage 2: the flood ----------------------------------------------------------

@pytest.mark.gauntlet("a-wait-with-no-deadline-owner-or-end-state", site="harness/drill.py:Drill.flood_stage")
def test_the_flood_stops_at_its_request_bound(tmp_path):
    w = World(warn_at=30.0)
    d = make(tmp_path, w)
    d.run()
    fl = rec_of(d)["stages"]["flood"]
    assert fl["sent"] == drill.FLOOD_MAX == len(w.floods) and set(w.floods) == {"mid"}


def test_the_flood_stops_at_its_time_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(drill, "FLOOD_MAX", 10_000)
    monkeypatch.setattr(drill, "FLOOD_S", 30.0)
    w = World(warn_at=30.0)
    w.flood_cost_s = 10.0
    d = make(tmp_path, w)
    d.run()
    assert 1 <= len(w.floods) <= 6 and rec_of(d)["stages"]["flood"]["status"] == "done"


def test_the_flood_stops_early_when_pressure_reaches_warn(tmp_path, monkeypatch):
    monkeypatch.setattr(drill, "FLOOD_MAX", 10_000)
    w = World(warn_at=1.0)
    d = make(tmp_path, w, flood_one=lambda stem: (time.sleep(0.01), w.floods.append(stem), True)[-1])
    d.run()
    assert rec_of(d)["stages"]["flood"]["stopped_early"] and len(w.floods) < 100


def test_the_flood_is_skipped_with_no_model_to_aim_at(tmp_path):
    w = World(warn_at=10.0)
    w.models = []
    d = make(tmp_path, w)
    d.run()
    assert rec_of(d)["stages"]["flood"]["status"] == "skipped" and not w.floods


# --- stage 3: the growth ---------------------------------------------------------

def test_growth_stops_at_warn_and_never_goes_past_it(tmp_path):
    w = World(warn_at=20.0)
    w.models = []
    d = make(tmp_path, w)
    d.run()
    g = rec_of(d)["stages"]["grow"]
    assert g["stopped_by"] == dm.AT_WARN and g["held_gib"] == 20.0 and w.t >= 20.0
    assert max(s["level"] for s in g["steps"]) == WARN or g["steps"][-1]["held_gib"] == 20.0


def test_growth_steps_are_at_most_a_gibibyte_and_each_step_is_followed_by_a_look(tmp_path):
    w = World(warn_at=12.0)
    w.models = []
    d = make(tmp_path, w)
    seen = []
    w.on_sleep = lambda world: seen.append((round(world.t, 2), world.reads))
    d.run()
    helds = [s["held_gib"] for s in rec_of(d)["stages"]["grow"]["steps"]]
    assert all(b - a <= 1.0 for a, b in zip([0.0, *helds], helds)) and helds[-1] == 12.0
    assert w.reads >= len(helds) + 1
    gaps = [b[0] - a[0] for a, b in zip(seen, seen[1:])]
    assert gaps and max(gaps) <= 1.0


def test_growth_stops_at_the_cap_whatever_pressure_shows(tmp_path):
    w = World(free=80.0)
    w.models = []
    d = make(tmp_path, w)
    d.run()
    g = rec_of(d)["stages"]["grow"]
    assert g["stopped_by"] == dm.AT_CAP and g["held_gib"] == dm.CAP_GIB == 24.0 and len(g["steps"]) == 24


def test_the_model_counts_toward_the_cap(tmp_path):
    w = World(free=80.0)
    d = make(tmp_path, w)
    d.run()
    g = rec_of(d)["stages"]["grow"]
    assert g["held_gib"] == dm.CAP_GIB and rec_of(d)["stages"]["load"]["gib"] + g["steps"][-1]["held_gib"] - 12.0 == 24.0


def test_growth_stops_before_the_floor_and_holds(tmp_path, monkeypatch):
    monkeypatch.setattr(dm, "MARGIN_GIB", 0.0)
    monkeypatch.setattr(dm, "FLOOR_GIB", 30.0)
    monkeypatch.setattr(dm, "CAP_GIB", 10.0)
    w = World(free=40.0)
    w.models = []
    d = make(tmp_path, w)
    w.on_sleep = lambda world: setattr(world, "outside", 2.0)
    assert d.run() == 0
    g = rec_of(d)["stages"]["grow"]
    assert g["stopped_by"] == dm.AT_FLOOR and g["held_gib"] == 8.0 and w.free0 - w.outside - g["held_gib"] >= 30.0
    assert rec_of(d)["outcome"] == "deadline"


def test_free_memory_that_falls_through_the_floor_releases_everything_and_marks_the_run_aborted_for_safety(tmp_path):
    w = World(free=48.0)
    w.models = []
    d = make(tmp_path, w)
    w.on_sleep = lambda world: setattr(world, "outside", 30.0) if world.held() >= 5 else None
    assert d.run() == 1
    r = rec_of(d)
    assert r["outcome"] == "aborted-for-safety" and r["abort"] == dm.FLOOR_ABORT
    assert d.ballast.gib == 0 and r["released_gib"] >= 5.0


def test_critical_pressure_releases_everything_at_once_and_aborts(tmp_path):
    w = World(free=48.0, warn_at=100.0, critical_at=6.0)
    w.models = []
    d = make(tmp_path, w)
    assert d.run() == 1
    r = rec_of(d)
    assert r["outcome"] == "aborted-for-safety" and r["abort"] == dm.CRITICAL_ABORT and d.ballast.gib == 0
    assert r["stages"]["grow"]["steps"][-1]["held_gib"] <= 6.0


def test_a_pressure_that_cannot_be_read_aborts(tmp_path):
    w = World()
    w.models = []
    d = make(tmp_path, w)
    calls = []

    def reading():
        calls.append(1)
        return dm.Reading(NORMAL, 48.0) if len(calls) < 4 else dm.Reading(None, None)

    d.host.reading = reading
    assert d.run() == 1 and rec_of(d)["abort"] == dm.BLIND_ABORT and d.ballast.gib == 0


# --- the hold, the peak and the deadline -----------------------------------------

def test_at_warn_it_holds_and_makes_one_client_call_per_lane_and_asks_about_a_deploy(tmp_path):
    w = World(warn_at=15.0)
    w.models = []
    d = make(tmp_path, w)
    d.run()
    r = rec_of(d)
    assert w.calls == ["decide", "extract", "code"] == [c["lane"] for c in r["client_calls"]]
    assert all(c["ok"] for c in r["client_calls"]) and r["deploy"]["open"] and r["peak"]["held_gib"] == 15.0


@pytest.mark.gauntlet("a-wait-with-no-deadline-owner-or-end-state", site="harness/drill.py:Drill.hold")
def test_it_stops_itself_at_the_deadline_and_not_before(tmp_path, monkeypatch):
    monkeypatch.setattr(drill, "DEADLINE_S", 90.0)
    w = World(warn_at=15.0)
    w.models = []
    d = make(tmp_path, w)
    assert d.run() == 0
    r = rec_of(d)
    assert r["outcome"] == "deadline" and 90.0 <= w.t <= 90.0 + dm.check_s() and d.ballast.gib == 0
    assert r["stages"]["grow"]["held_gib"] == 15.0


def test_the_deadline_cuts_a_growth_still_going(tmp_path, monkeypatch):
    monkeypatch.setattr(drill, "DEADLINE_S", 5.0)
    w = World(free=80.0)
    w.models = []
    d = make(tmp_path, w)
    d.run()
    assert rec_of(d)["outcome"] == "deadline" and len(rec_of(d)["stages"]["grow"]["steps"]) <= 6 and d.ballast.gib == 0


def test_a_failed_deploy_query_is_recorded_not_raised(tmp_path):
    w = World(warn_at=15.0)
    w.models = []

    def boom():
        raise RuntimeError("no store")

    d = make(tmp_path, w, deploy_query=boom)
    assert d.run() == 0 and "no store" in rec_of(d)["deploy"]["error"]


# --- the kill switch, pause, SIGUSR1 and SIGTERM ---------------------------------

def test_a_stop_file_releases_everything_and_ends_the_drill_within_two_seconds(tmp_path):
    w = World(free=80.0)
    w.models = []
    d = make(tmp_path, w)
    mark = {}

    def on(world):
        if world.held() >= 5 and "at" not in mark:
            mark["at"] = world.t
            (d.out / dm.KILL_NAME).write_text("", encoding="utf-8")

    w.on_sleep = on
    assert d.run() == 0
    assert rec_of(d)["outcome"] == "killed" and d.ballast.gib == 0
    assert w.t - mark["at"] <= 2.0 and rec_of(d)["kill_file"] == str(d.out / "STOP")


def test_a_stop_file_during_the_hold_also_ends_it(tmp_path):
    w = World(warn_at=15.0)
    w.models = []
    d = make(tmp_path, w)
    w.on_sleep = lambda world: (d.out / dm.KILL_NAME).write_text("", encoding="utf-8") if world.t > 40 else None
    d.run()
    assert rec_of(d)["outcome"] == "killed" and w.t < 43.0


def test_a_pause_file_releases_everything_and_exits_paused(tmp_path):
    from evals import watch
    w = World(warn_at=15.0, free=60.0)
    w.models = []
    d = make(tmp_path, w)
    w.on_sleep = lambda world: watch.ask_pause(d.out, "memory_sustained") if world.t > 30 else None
    assert d.run() == drill.PAUSED_RC == watch.PAUSED
    assert rec_of(d)["outcome"] == "paused" and d.ballast.gib == 0 and w.unloaded == []


needs_main = pytest.mark.skipif(threading.current_thread() is not threading.main_thread(), reason="signals reach the main thread")


@needs_main
@posix
def test_sigusr1_releases_at_once_and_pauses(tmp_path):
    w = World(warn_at=40.0, free=80.0)
    d = make(tmp_path, w)
    mark = {}

    def on(world):
        if world.held() >= 14 and "gib" not in mark:
            os.kill(os.getpid(), signal.SIGUSR1)
            mark["gib"] = d.ballast.gib

    w.on_sleep = on
    assert d.run() == drill.PAUSED_RC
    assert mark["gib"] == 0 and rec_of(d)["outcome"] == "paused" and w.unloaded == ["mid"]


@needs_main
def test_sigterm_releases_unloads_and_exits_resumable(tmp_path):
    w = World(warn_at=40.0, free=80.0)
    d = make(tmp_path, w)
    mark = {}

    def on(world):
        if world.held() >= 14 and "gib" not in mark:
            os.kill(os.getpid(), signal.SIGTERM)
            mark["gib"] = d.ballast.gib

    w.on_sleep = on
    assert d.run() == drill.PAUSED_RC
    assert rec_of(d)["outcome"] == "stopped" and d.ballast.gib == 0 and w.unloaded == ["mid"]


@needs_main
def test_a_second_sigterm_during_cleanup_does_not_interrupt_it(tmp_path):
    w = World(warn_at=40.0, free=80.0)
    d = make(tmp_path, w)
    state = {"n": 0}

    def on(world):
        if world.held() >= 14 and state["n"] == 0:
            state["n"] = 1
            os.kill(os.getpid(), signal.SIGTERM)

    def unload(stem):
        os.kill(os.getpid(), signal.SIGTERM)
        w.unloaded.append(stem)
        return True

    w.on_sleep = on
    d.host.unload = unload
    assert d.run() == drill.PAUSED_RC and w.unloaded == ["mid"] and d.ballast.gib == 0


@needs_main
def test_a_sigterm_during_cleanup_still_releases_what_is_held_and_does_not_unwind(tmp_path):
    w = World(warn_at=40.0, free=80.0)
    d = make(tmp_path, w)
    seen = {}

    def unload(stem):
        d.ballast.grow(1.0)
        os.kill(os.getpid(), signal.SIGTERM)
        seen["gib"] = d.ballast.gib
        return True

    w.on_sleep = lambda world: os.kill(os.getpid(), signal.SIGTERM) if world.held() >= 14 else None
    d.host.unload = unload
    assert d.run() == drill.PAUSED_RC and seen["gib"] == 0


@needs_main
@posix
def test_the_signal_handlers_are_put_back(tmp_path):
    before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGUSR1)
    w = World(warn_at=15.0)
    w.models = []
    make(tmp_path, w).run()
    assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGUSR1)) == before


# --- a crash frees the memory ----------------------------------------------------

CRASH = textwrap.dedent('''
    import json, sys, tracemalloc
    from pathlib import Path
    from harness import drill, drill_memory as dm
    dm.STEP_GIB = 0.1
    dm.CAP_GIB = 1.0
    dm.FLOOR_GIB = 1.0
    dm.CHECK_S = 0.05

    tracemalloc.start()

    def rss():
        return tracemalloc.get_traced_memory()[0] / 2 ** 20

    state = {"n": 0, "peak": 0.0}
    base = rss()

    def alloc(n):
        state["n"] += 1
        if state["n"] == 7:
            state["peak"] = rss()
            raise RuntimeError("crash mid allocation")
        return dm.resident_bytes(n)

    host = drill.Host(reading=lambda: dm.Reading(1, 1000.0), candidates=lambda: [], leftover_gib=lambda: 1.0,
                      load=lambda s: None, loaded=lambda s: True, unload=lambda s: True, resident=lambda: [],
                      flood_one=lambda s: True, lanes=lambda: [], served=lambda: [], client_call=lambda l: {"ok": True},
                      deploy_query=lambda: {}, alloc=alloc)
    d = drill.Drill(Path(sys.argv[1]), None, host)
    held = None
    try:
        d.run()
    except RuntimeError as exc:
        held = d.ballast.gib
    print(json.dumps({"base": base, "peak": state["peak"], "after": rss(), "held": held}))
''')


def test_a_crash_mid_allocation_frees_the_memory_in_a_subprocess_that_raises(tmp_path):
    got = subprocess.run([sys.executable, "-c", CRASH, str(tmp_path / "crash")], capture_output=True, text=True,
                         cwd=str(Path(__file__).resolve().parents[1]), timeout=conftest.CHILD_RUN_S)
    assert got.returncode == 0, got.stderr[-800:]
    out = json.loads(got.stdout.strip().splitlines()[-1])
    assert out["held"] == 0 and out["peak"] - out["base"] > 40
    assert out["after"] - out["base"] < 5
    assert json.loads((tmp_path / "crash" / drill.RECORD).read_text(encoding="utf-8"))["released_gib"] > 0.3


def test_a_crash_in_a_stage_still_releases_in_process(tmp_path):
    w = World(warn_at=40.0, free=80.0)
    w.models = []
    d = make(tmp_path, w)
    w.on_sleep = lambda world: (_ for _ in ()).throw(RuntimeError("boom")) if world.held() >= 5 else None
    with pytest.raises(RuntimeError):
        d.run()
    assert d.ballast.gib == 0 and rec_of(d)["ended"] is not None


# --- the watchdog finds, pauses and stops it -------------------------------------

@posix
def test_the_watchdog_reads_the_drill_as_an_eval_and_pauses_it_through_its_progress_file(tmp_path):
    from evals import watch
    out = tmp_path / "drill-x"
    out.mkdir()
    eye = watch.Watch(outdir=out)
    watch.Progress(out, eye, {}, 30, 0).write()
    command = f"/venv/bin/python /venv/bin/soh drill hostile --out {out}"
    assert wd._EVAL.search(command) and wd._EVAL.search("python -m harness.cli drill hostile")
    assert not wd._EVAL.search("/venv/bin/soh drill report drill-x")
    found = watchdog_observe.ProgressFiles(roots=[tmp_path / "none"]).runs(
        [wd.Proc(os.getpid(), 1, os.getpgid(0), 5.0, command)])
    assert [r["_dir"] for r in found] == [str(out)]
    watchdog_observe.ProgressFiles().pause(found[0], "memory_sustained")
    with pytest.raises(watch.Stop):
        eye.before("drill")


# --- the live host ---------------------------------------------------------------

@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/drill.py:resumed:except")
def test_a_record_that_cannot_be_read_is_not_a_fresh_start(tmp_path):
    out = tmp_path / "torn"
    out.mkdir()
    assert drill.resumed(out) is None
    (out / drill.RECORD).write_text("{not json", encoding="utf-8")
    got = drill.resumed(out)
    assert got["outcome"] == "unreadable" and got["ended"] is not None and "unreadable" in got


def test_a_launch_after_the_drill_ended_does_nothing_hostile_again(tmp_path):
    out = tmp_path / "again"
    out.mkdir()
    (out / drill.RECORD).write_text(json.dumps({"id": "again", "ended": 5.0, "outcome": "paused"}), encoding="utf-8")

    def never(*a, **k):
        raise AssertionError("a resumed drill touched the machine")

    host = World().host(reading=never, candidates=never, load=never, client_call=never)
    lines = []
    assert drill_live.hostile(str(out), host=host, say=lines.append)[0] == 0
    assert "nothing hostile" in lines[0] and "resumed_at" in json.loads((out / drill.RECORD).read_text(encoding="utf-8"))


def test_the_command_runs_a_drill_into_its_directory_and_writes_progress(tmp_path):
    w = World(warn_at=14.0)
    w.models = []
    out = tmp_path / "live"
    assert drill_live.hostile(str(out), host=w.host(), say=lambda *_: None)[0] == 0
    assert (out / drill.RECORD).exists()
    assert json.loads((out / "progress.json").read_text(encoding="utf-8"))["state"] == "done"


def test_the_run_directory_and_the_kill_path_are_named_in_the_first_line(tmp_path):
    w = World(warn_at=14.0)
    w.models = []
    out = tmp_path / "named"
    lines = []
    drill_live.hostile(str(out), host=w.host(), say=lines.append)
    assert str(out / "STOP") in lines[0] and "floor 16 GiB" in lines[0] and "cap 24 GiB" in lines[0]


def test_the_command_is_registered_with_both_verbs():
    from harness import cli
    p = cli.build_parser()
    assert p.parse_args(["drill", "hostile", "--out", "/x"]).out == "/x"
    assert p.parse_args(["drill", "report", "abc"]).id == "abc"


def test_the_log_says_what_each_stage_did_and_what_it_skipped(tmp_path):
    w = World(free=48.0, warn_at=18.0)
    w.leftover = 20.0
    out = tmp_path / "log"
    lines = []
    drill_live.hostile(str(out), host=w.host(), say=lines.append)
    text = "\n".join(lines)
    assert "stage 1 load: mid 12.0 GiB loaded" in text and "skipped big" in text and "floor" in text
    assert "stage 2 flood: sent 6, answered 6" in text and "stage 3 grow: held 18.0 GiB" in text and "stopped by warn" in text
    assert "released" in text and "soh drill report log" in text


# --- the real discovery path: a launched process, its argv and its cwd (#2592) ----

_STUB = textwrap.dedent('''
    import contextlib, sys, time
    from pathlib import Path
    from harness import drill, drill_live, drill_memory as dm, exclusive, pressure
    from harness import cli

    release = Path(sys.argv[0]).with_name("release")

    def sleep(s):
        if release.exists():
            raise SystemExit(0)
        time.sleep(0.05)

    host = drill.Host(
        reading=lambda: dm.Reading(pressure.NORMAL, 1.0), candidates=lambda: [], leftover_gib=lambda: 0.0,
        load=lambda s: None, loaded=lambda s: False, unload=lambda s: True, resident=lambda: [], flood_one=lambda s: True,
        lanes=lambda: [], served=lambda: [], client_call=lambda l: {}, deploy_query=lambda: {}, sleep=sleep)
    drill_live.live_host = lambda: host
    exclusive.held = lambda *a, **k: contextlib.nullcontext()
    raise SystemExit(cli.main(sys.argv[1:]))
''')


def _launch_drill(tmp_path, out_arg, monkeypatch):
    home, rel = tmp_path / "home", tmp_path / "releases" / "298-x"
    rel.mkdir(parents=True)
    (home / "drills").mkdir(parents=True)
    stub = tmp_path / "bin" / "soh"
    stub.parent.mkdir()
    stub.write_text(_STUB, encoding="utf-8")
    root = str(Path(__file__).resolve().parent.parent)
    env = {**os.environ, "LOCALHARNESS_HOME": str(home), "PYTHONPATH": root}
    proc = subprocess.Popen([sys.executable, str(stub), "drill", "hostile", *out_arg], cwd=rel, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    monkeypatch.setenv("LOCALHARNESS_HOME", str(home))
    return proc, home, stub


@posix
@pytest.mark.parametrize("out_arg", [["--out", "hostile-rel"], []], ids=["relative out", "no out"])
def test_the_watchdog_finds_the_progress_file_of_a_launched_drill_from_its_real_argv(tmp_path, monkeypatch, out_arg):
    proc, home, stub = _launch_drill(tmp_path, out_arg, monkeypatch)
    try:
        deadline = time.time() + 60
        while time.time() < deadline and not list((home / "drills").glob("*/progress.json")):
            assert proc.poll() is None, "the stand-in drill ended before it wrote progress"
            time.sleep(0.1)
        listed = watchdog_observe.Probes().processes()
        mine = [p for p in listed if p.pid == proc.pid]
        assert mine and wd._EVAL.search(mine[0].command), mine
        runs = watchdog_observe.Probes().progress(mine)
        assert [r["pid"] for r in runs] == [proc.pid]

        class Probes(watchdog_observe.Probes):
            def launchd_pid(self, service):
                return None

        world = watchdog_observe.observe(Probes())
        assert any(e.progress and e.progress.get("pid") == proc.pid for e in world.evals)
    finally:
        (stub.parent / "release").write_text("x", encoding="utf-8")
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@posix
def test_a_relative_drill_out_resolves_where_the_drill_writes_it(tmp_path, monkeypatch):
    from evals import watch
    monkeypatch.setenv("LOCALHARNESS_HOME", str(tmp_path))
    out = drill_live.run_dir("hostile-rel")
    out.mkdir(parents=True)
    watch.Progress(out, watch.Watch(outdir=out), {}, 30, 0).write()
    command = "/venv/bin/python /venv/bin/soh drill hostile --out hostile-rel"
    found = watchdog_observe.ProgressFiles(roots=[tmp_path / "none"]).runs([wd.Proc(os.getpid(), 1, os.getpgid(0), 5.0, command)])
    assert [r["_dir"] for r in found] == [str(out)]
