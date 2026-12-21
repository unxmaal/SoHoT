"""The hostile drill's progress file is in wall time, the watchdog reads an impossible one as unreadable, and the drill holds the GPU lock so contention can pause it (#2566)."""
import contextlib
import json
import time

import pytest

from harness import drill, drill_live, exclusive, serving_accept as sa, watchdog as wd, watchdog_observe
from tests.test_hostile_drill_2322 import World, make
from tests.test_watchdog import Fake, P

HOSTILE = "uv run soh drill hostile --out /x"


def _progress(tmp_path, **over):
    w = World(warn_at=14.0)
    w.models = []
    w.t = 5.0
    d = make(tmp_path, w, wall=lambda: 1_797_879_946.0 + w.t)
    from evals import watch
    d.progress = watch.Progress(tmp_path / "d1", d.eye, {}, 4, 0)
    d.progress.started = 1_797_879_946.0
    d.run()
    return json.loads((tmp_path / "d1" / "progress.json").read_text(encoding="utf-8")), w


def test_the_drills_progress_time_is_wall_time_beside_its_epoch_start(tmp_path):
    got, _ = _progress(tmp_path)
    assert got["started_at"] <= got["last_progress_at"] <= 1_797_879_946.0 + 1e5
    assert wd.unreadable_progress(got, got["last_progress_at"] + 1) == ""


def test_a_monotonic_progress_time_is_unreadable_and_never_a_stall():
    run = {"started_at": 1_797_879_946.0, "last_progress_at": 2_278_252.0, "done": 0, "total": 28}
    now = 1_797_880_203.0
    assert "before started_at" in wd.unreadable_progress(run, now)
    assert wd._idle_s(run, now) is None


def test_a_progress_time_in_the_future_is_unreadable():
    run = {"started_at": 100.0, "last_progress_at": 5000.0}
    assert "in the future" in wd.unreadable_progress(run, 1000.0) and wd._idle_s(run, 1000.0) is None


def test_a_stalled_run_with_a_real_progress_time_is_still_stopped():
    run = {"started_at": 1000.0, "last_progress_at": 1100.0}
    assert wd.unreadable_progress(run, 9000.0) == "" and wd._idle_s(run, 9000.0) == pytest.approx(7900.0)


def _wake(tmp_path, run, act=True):
    from harness import memory_store as ms
    from tests.test_watchdog import Hand
    fake = Fake(tmp_path, procs=[P(5000, 865, 5000, 300, HOSTILE), P(5001, 5000, 5000, 299, HOSTILE)], jobs={"6963": 5000},
                rows={"6963": {"state": "running", "title": "drill", "requested_by": "cli"}}, progress=[{**run, "pid": 5001}],
                lock={"kind": "eval", "pid": 5000, "pgid": 5000})
    hand, said = Hand(), []
    wd.wake(ms.connect(), fake, hand, act=act, now=1_797_880_203.0, say=said.append)
    return hand.done, said


def test_the_watchdog_does_not_stop_a_drill_with_an_impossible_progress_time(tmp_path):
    done, said = _wake(tmp_path, {"started_at": 1_797_879_946.0, "last_progress_at": 2_278_252.0, "done": 0, "total": 28})
    assert not [d for d in done if d[1].startswith("eval")] and not any("no_progress" in ln for ln in said)


def test_the_watchdog_says_so_when_it_will_not_judge_a_progress_time(tmp_path):
    _, said = _wake(tmp_path, {"started_at": 1_797_879_946.0, "last_progress_at": 2_278_252.0, "done": 0, "total": 28})
    assert any("unreadable progress for eval pgid 5000" in ln and "before started_at" in ln for ln in said), said


def test_a_stalled_drill_with_a_real_progress_time_is_still_stopped(tmp_path):
    _, said = _wake(tmp_path, {"started_at": 1_797_876_000.0, "last_progress_at": 1_797_876_100.0, "done": 0, "total": 28})
    assert any("eval pgid 5000: no_progress" in ln for ln in said) and not any("unreadable progress" in ln for ln in said), said


def test_the_simulation_reads_the_drills_real_progress_file_with_the_real_criterion(tmp_path):
    got, _ = sa.simulate(tmp_path)
    assert got["overall"] == "PASS"
    prog = json.loads((tmp_path / "simulated" / "progress.json").read_text(encoding="utf-8"))
    assert prog["last_progress_at"] >= sa.START and prog["started_at"] == sa.START


def test_the_simulation_fails_when_the_drill_writes_a_progress_time_in_the_wrong_clock(tmp_path, monkeypatch):
    real = drill.Drill.beat

    def monotonic_beat(self, *a, **k):
        keep = self.host.wall
        self.host.wall = self.host.clock
        try:
            real(self, *a, **k)
        finally:
            self.host.wall = keep
    monkeypatch.setattr(drill.Drill, "beat", monotonic_beat)
    with pytest.raises(RuntimeError, match="before started_at"):
        sa.simulate(tmp_path)


def test_the_live_drill_holds_the_gpu_while_it_runs(tmp_path, monkeypatch):
    held = []

    @contextlib.contextmanager
    def fake_held(kind, **kw):
        held.append(("enter", kind, kw.get("deadline_s")))
        yield False
        held.append(("exit",))
    monkeypatch.setattr(exclusive, "held", fake_held)
    w = World(warn_at=14.0)
    w.models = []
    ran = []
    host = w.host(reading=lambda: (ran.append(len(held)), w.reading())[1])
    assert drill_live.hostile(str(tmp_path / "live"), host=host, say=lambda *_: None)[0] == 0
    assert held == [("enter", "eval", drill.DEADLINE_S), ("exit",)] and ran and set(ran) == {1}


def _contention_world(tmp_path, lock):
    now = 1_797_879_946.0 + 300
    fake = Fake(tmp_path, procs=[P(865, 1, 865, 9000, "queue worker"), P(5000, 865, 5000, 300, HOSTILE),
                                 P(5001, 5000, 5000, 299, HOSTILE)], jobs={"6963": 5000},
                rows={"6963": {"state": "running", "title": "drill", "requested_by": "cli"}}, lock=lock,
                contention={"hold": None, "requests": [("sohot-code", now - 120)]})
    return watchdog_observe.observe(fake, None, now)


def test_a_drill_that_holds_the_lock_itself_is_paused_for_a_served_client(tmp_path):
    found, _ = wd.judge(_contention_world(tmp_path, {"kind": "eval", "pid": 5000, "pgid": 5000}))
    assert [f.subject.key for f in found if f.criterion == "contention"] == ["job 6963"]


def test_a_job_whose_lease_only_its_worker_holds_is_never_judged_for_contention(tmp_path):
    found, _ = wd.judge(_contention_world(tmp_path, {"kind": "reserved", "pid": 865, "pgid": 865}))
    assert [f for f in found if f.criterion == "contention"] == []
