"""A released lane loads again at once for a work request and stays held for the hour; idle stems are released under pressure with no window open. #2322."""
from __future__ import annotations

import json
import time

import pytest

from harness import demand, gateway_switch, interactive, pressure, screen_window, serving_hold
from harness import memory_store as ms
from harness import watchdog as wd
from harness.commands import demand as demand_cmd
from test_idle_window_2087 import CODE, DECIDE, Clock, Server, _asked, night  # noqa: F401 - night is a fixture
from tests.test_watchdog import Fake

NOW = time.mktime((2026, 12, 2, 12, 30, 0, 0, 0, -1))
BOUNDARY = time.mktime((2026, 12, 2, 13, 0, 0, 0, 0, -1))
PLAN = {"url": "http://127.0.0.1:18083", "lanes": {"code": {"stem": CODE}, "decide": {"stem": DECIDE}}}
CALM = lambda: pressure.Pressure(level=1)  # noqa: E731
WARN = lambda: pressure.Pressure(level=2)  # noqa: E731


def _released(*stems):
    server = Server()
    for s in stems:
        server.status[s] = "unloaded"
    return server


def _watch(server, gone=(DECIDE,), kept=(CODE,), start=None):
    clock = Clock()
    return serving_hold.Watcher(PLAN, gone, kept, start_at=NOW - 60 if start is None else start, get=server.get,
                                post=server.post, sleep=clock.sleep, clock=clock, wall=lambda: NOW, say=lambda m: None)


def test_a_work_request_reloads_a_released_lane_at_once_and_holds_it_for_the_hour(night):
    server = _released(DECIDE)
    watch = _watch(server)
    _asked(NOW - 10, lane="decide", alias="sohot-decide")
    assert watch.poll_once() == [DECIDE]
    assert server.status[DECIDE] == "loaded" and watch.reloaded == [DECIDE]
    assert DECIDE in serving_hold.hour_held(NOW) and DECIDE in screen_window.hour_keep(now=NOW)
    assert serving_hold.hour_held(serving_hold.hour_end(NOW) + 1) == set(), "the hold ends with the hour"


@pytest.mark.parametrize("kind", ["smoke", "eval", "discover", "watchdog", "internal"])
def test_a_request_that_is_not_work_does_not_reload(night, kind):
    server = _released(DECIDE)
    _asked(NOW - 10, lane="decide", alias="sohot-decide", purpose=kind)
    assert _watch(server).poll_once() == []
    assert server.status[DECIDE] == "unloaded" and server.calls == []
    assert serving_hold.hour_held(NOW) == set() and serving_hold.reloads() == []


def test_a_work_request_from_before_the_window_or_on_a_kept_lane_reloads_nothing(night):
    server = _released(DECIDE)
    _asked(NOW - 600, lane="decide", alias="sohot-decide")
    _asked(NOW - 10, lane="code", alias="sohot-code")
    assert _watch(server).poll_once() == [] and server.calls == []


def test_the_reload_is_timed_from_the_request_and_recorded(night):
    server = _released(DECIDE)
    _asked(NOW - 20, lane="decide", alias="sohot-decide")
    _watch(server).poll_once()
    (row,) = serving_hold.reloads()
    assert row["lane"] == "decide" and row["stem"] == DECIDE and row["where"] == "window" and row["ok"]
    assert row["latency_s"] >= 19 and row["load_s"] >= 0
    assert "median" in serving_hold.lines([row])[0] and "decide (window): loaded" in serving_hold.lines([row])[1]
    assert serving_hold.reloads(NOW + 3600) == []


def test_a_reload_that_does_not_load_is_recorded_as_such_and_not_held(night):
    server = _released(DECIDE)
    server.post = lambda path, body: (_ for _ in ()).throw(RuntimeError("no memory"))
    _asked(NOW - 10, lane="decide", alias="sohot-decide")
    w = _watch(server)
    assert w.poll_once() == [] and w.pending == {DECIDE}
    (row,) = serving_hold.reloads()
    assert not row["ok"] and "no memory" in row["why"]
    assert serving_hold.hour_held(NOW) == set()


def test_a_window_that_was_reloaded_mid_way_restores_without_a_failed_alert(night, monkeypatch, capsys):
    monkeypatch.setattr(serving_hold, "POLL_S", 0.01)
    _asked(NOW - 3 * 86400, lane="code")
    server, clock, said = Server(), Clock(), []
    with screen_window.opened(3600.0, "a screen", get=server.get, post=server.post, sleep=clock.sleep, clock=clock,
                              say=said.append, now=NOW) as gone:
        assert gone == [DECIDE] and server.status[DECIDE] == "unloaded"
        _asked(NOW + 1, lane="decide", alias="sohot-decide")
        end = time.monotonic() + 10
        while server.status[DECIDE] != "loaded" and time.monotonic() < end:
            time.sleep(0.02)
        assert server.status[DECIDE] == "loaded", "the lane loaded while the window was still open"
    assert not any("NOT restored" in m for m in said) and any("restored" in m for m in said)
    assert [r["where"] for r in serving_hold.reloads()] == ["window"]
    assert server.calls.count(("/models/load", DECIDE)) == 1


def test_a_window_with_no_work_request_reloads_nothing(night, monkeypatch):
    monkeypatch.setattr(serving_hold, "POLL_S", 0.01)
    _asked(NOW - 3 * 86400, lane="code")
    server, clock = Server(), Clock()
    with screen_window.opened(3600.0, "a screen", get=server.get, post=server.post, sleep=clock.sleep, clock=clock,
                              say=lambda m: None, now=NOW):
        time.sleep(0.1)
    assert serving_hold.reloads() == [] and server.calls.count(("/models/load", DECIDE)) == 1, "only the restore"


def test_a_failed_reload_check_in_a_window_says_so_and_leaves_the_restore(night, monkeypatch, capsys):
    monkeypatch.setattr(serving_hold, "POLL_S", 0.01)
    w = _watch(_released(DECIDE))
    w.plan = {"lanes": {"decide": None}}
    w.start()
    end = time.monotonic() + 10
    err = ""
    while "reload check failed" not in err and time.monotonic() < end:
        time.sleep(0.02)
        err += capsys.readouterr().err
    w.stop()
    assert "reload check failed" in err


class WallClock:
    """time.time as a test sets it; the code under test must read it when it runs."""

    def __init__(self, monkeypatch, at):
        self.at = at
        monkeypatch.setattr(time, "time", lambda: self.at)


@pytest.mark.parametrize("before,after", [(BOUNDARY - 1, BOUNDARY + 1), (NOW, BOUNDARY + 1), (BOUNDARY - 1, BOUNDARY + 3600)])
def test_a_hold_runs_to_the_end_of_the_hour_the_clock_was_in_when_the_lane_reloaded(night, monkeypatch, before, after):
    wall = WallClock(monkeypatch, before)
    server = _released(DECIDE)
    clock = Clock()
    watch = serving_hold.Watcher(PLAN, (DECIDE,), (CODE,), start_at=before - 60, get=server.get, post=server.post,
                                 sleep=clock.sleep, clock=clock, say=lambda m: None)
    _asked(before - 10, lane="decide", alias="sohot-decide")
    assert watch.poll_once() == [DECIDE]
    assert serving_hold.hour_held() == {DECIDE}
    wall.at = after
    assert serving_hold.hour_held() == set(), "the hold ended with the hour it began in"


def test_a_window_opened_one_second_before_the_hour_holds_that_hours_lanes_whatever_the_clock_does_next(night, monkeypatch):
    wall = WallClock(monkeypatch, BOUNDARY - 1)
    monkeypatch.setattr(serving_hold, "POLL_S", 0.01)
    _asked(BOUNDARY - 1 - 3 * 86400, lane="code")
    server, clock, said = Server(), Clock(), []
    with screen_window.opened(3600.0, "a screen", get=server.get, post=server.post, sleep=clock.sleep, clock=clock,
                              say=said.append) as gone:
        assert gone == [DECIDE]
        wall.at = BOUNDARY + 1
        _asked(BOUNDARY + 1, lane="decide", alias="sohot-decide")
        end = time.monotonic() + 10
        while server.status[DECIDE] != "loaded" and time.monotonic() < end:
            time.sleep(0.02)
        assert server.status[DECIDE] == "loaded"
    assert not any("NOT restored" in m for m in said)
    assert [r["where"] for r in serving_hold.reloads()] == ["window"]


def _split_hour(night):
    """Pinned stems with no work this hour of the day and none live: both released."""
    _asked(NOW - 3 * 86400 + 5 * 3600, lane="code")


def _tick(server, now=NOW, sampler=WARN, act=True):
    from harness import memory_store as store
    conn, clock = store.connect(), Clock()
    try:
        return serving_hold.tick(conn, now, act=act, get=server.get, post=server.post, sampler=sampler, sleep=clock.sleep,
                                 clock=clock)
    finally:
        conn.close()


def test_pressure_above_normal_releases_the_stems_no_hour_needs_with_no_window_open(night):
    server = Server()
    out = _tick(server)
    assert set(server.status.values()) == {"unloaded"}, out
    assert set(serving_hold.released_at()) == {CODE, DECIDE}


def test_normal_pressure_releases_nothing(night):
    server = Server()
    assert _tick(server, sampler=CALM) == [] and set(server.status.values()) == {"loaded"} and server.calls == []


def test_an_unknown_pressure_releases_nothing(night):
    server = Server()
    _tick(server, sampler=lambda: pressure.Pressure())
    assert server.calls == []


def test_a_lane_the_hour_holds_is_not_released_under_pressure(night):
    _asked(NOW - 3 * 86400, lane="code")
    server = Server()
    _tick(server)
    assert server.status == {CODE: "loaded", DECIDE: "unloaded"}


def test_a_stem_reloaded_this_hour_is_not_released_again(night):
    serving_hold.hold_hour([DECIDE], NOW)
    server = Server()
    _tick(server)
    assert server.status == {CODE: "unloaded", DECIDE: "loaded"}


def test_a_request_in_flight_keeps_the_stems(night):
    server = Server()
    server.get_ = server.get
    server.get = lambda path: [{"is_processing": True}] if path.startswith("/slots") else server.get_(path)
    _tick(server)
    assert server.calls == [] and serving_hold.released_at() == {}


def test_a_dry_run_changes_nothing(night):
    server = Server()
    out = _tick(server, act=False)
    assert server.calls == [] and serving_hold.released_at() == {} and "would release" in " ".join(out)


def test_an_open_window_is_left_to_its_own_watcher(night):
    gateway_switch.start_drain(time.time() + 600, node=interactive.WINDOW)
    try:
        server = Server()
        assert _tick(server) == [] and server.calls == []
    finally:
        gateway_switch.stop_drain(node=interactive.WINDOW)


def test_a_work_request_reloads_a_stem_released_outside_a_window_and_holds_it(night):
    server = Server()
    _tick(server, now=NOW)
    assert set(server.status.values()) == {"unloaded"}
    _asked(NOW + 30, lane="decide", alias="sohot-decide")
    out = _tick(server, now=NOW + 60, sampler=CALM)
    assert server.status == {CODE: "unloaded", DECIDE: "loaded"}, out
    assert set(serving_hold.released_at()) == {CODE} and DECIDE in serving_hold.hour_held(NOW + 60)
    (row,) = serving_hold.reloads()
    assert row["where"] == "idle" and row["lane"] == "decide"
    _tick(server, now=NOW + 120)
    assert server.status[DECIDE] == "loaded", "held for the rest of the hour even under pressure"


@pytest.mark.parametrize("kind", ["smoke", "eval", "discover"])
def test_a_request_that_is_not_work_leaves_a_released_stem_released(night, kind):
    server = Server()
    _tick(server, now=NOW)
    _asked(NOW + 30, lane="decide", alias="sohot-decide", purpose=kind)
    _tick(server, now=NOW + 60, sampler=CALM)
    assert set(server.status.values()) == {"unloaded"}


def test_a_request_before_the_release_does_not_reload(night):
    _asked(NOW - 30, lane="decide", alias="sohot-decide")
    server = Server()
    serving_hold._mark({DECIDE: NOW})
    server.status[DECIDE] = "unloaded"
    _tick(server, now=NOW + 60, sampler=CALM)
    assert server.status[DECIDE] == "unloaded"


def test_a_hold_that_fails_says_so_and_changes_nothing(night):
    server = Server()

    def broken():
        raise RuntimeError("no sysctl")

    out = _tick(server, sampler=broken)
    assert out and "failed (no sysctl)" in out[0] and server.calls == []


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/serving_hold.py:_read:except")
def test_an_unreadable_hour_record_holds_every_pinned_stem_and_says_so(night, capsys):
    assert serving_hold.hour_held(NOW) == set(), "control: no record holds nothing"
    interactive.plan_path().with_name(serving_hold.HOUR_NAME).write_text("{not json", encoding="utf-8")
    assert serving_hold.hour_held(NOW) == {CODE, DECIDE}
    assert "could not be read" in capsys.readouterr().err
    server = Server()
    _tick(server)
    assert server.calls == [], "an unreadable record never releases a stem"


def test_a_line_of_the_reload_log_that_does_not_parse_is_skipped(night):
    path = serving_hold.reloads_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("garbage\n" + json.dumps({"at": NOW, "lane": "code", "where": "idle", "ok": True, "latency_s": 2.0,
                                              "load_s": 1.0}) + "\n", encoding="utf-8")
    assert [r["lane"] for r in serving_hold.reloads()] == ["code"]


def test_soh_demand_reports_the_reloads(night, capsys, monkeypatch):
    WallClock(monkeypatch, NOW + 5)
    server = _released(DECIDE)
    _asked(NOW - 10, lane="decide", alias="sohot-decide")
    _watch(server).poll_once()
    conn = ms.connect()
    try:
        rep = demand.report(conn, days=1, plan=interactive.read())
    finally:
        conn.close()
    assert [r["lane"] for r in rep["reloads"]] == ["decide"]
    demand_cmd.cmd_demand(type("A", (), {"days": 1, "day": ""})())
    assert "reload(s) for a work request" in capsys.readouterr().out


@pytest.mark.parametrize("act", [True, False])
def test_the_watchdog_wake_runs_the_hold_and_says_what_it_did(night, tmp_path, act):
    seen, said = [], []

    def hold(conn, now, act):
        seen.append((now, act))
        return ["serving hold: released x"]

    conn = ms.connect()
    try:
        wd.wake(conn, Fake(tmp_path), act=act, now=NOW, say=said.append, hold=hold)
    finally:
        conn.close()
    assert seen == [(NOW, act)]
    assert ("serving hold: released x" if act else "[dry-run] serving hold: released x") in said


@pytest.mark.gauntlet("a-wait-with-no-deadline-owner-or-end-state", site="harness/serving_hold.py:Watcher._run")
def test_the_window_watcher_ends_when_told_even_with_nothing_asked(night, monkeypatch):
    monkeypatch.setattr(serving_hold, "POLL_S", 0.01)
    w = _watch(_released(DECIDE)).start()
    assert w._thread.is_alive() and w._thread.daemon
    w.stop()
    assert not w._thread.is_alive()


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/serving_hold.py:_write")
def test_the_hour_hold_and_the_released_record_each_end_with_their_own_key(night):
    serving_hold.hold_hour([DECIDE], NOW)
    assert serving_hold.hour_held(NOW) == {DECIDE}
    assert serving_hold.hour_held(serving_hold.hour_end(NOW) + 1) == set(), "the hour is the hold's key"
    server = Server()
    _tick(server, now=NOW)
    assert set(serving_hold.released_at()) == {CODE}, "the held stem is not recorded as released"
    server.status[CODE] = "loaded"
    _tick(server, now=NOW + 60, sampler=CALM)
    assert serving_hold.released_at() == {}, "a stem loaded again by anyone drops its record"
