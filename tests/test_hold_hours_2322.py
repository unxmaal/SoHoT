"""A pinned lane is held in the hours of the day it had work requests and released to batch work in the others; probe and eval requests do not count. #2322."""
from __future__ import annotations

import time
import urllib.request
from types import SimpleNamespace

import pytest

from harness import demand, interactive, purpose, screen_window, serving_probe
from harness import memory_store as ms
from test_idle_window_2087 import CODE, DECIDE, Clock, Server, _asked, night  # noqa: F401 - night is a fixture

DAY = 86400.0
NOW = time.mktime((2026, 11, 20, 10, 30, 0, 0, 0, -1))
PLAN = {"lanes": {"code": {"stem": CODE}, "decide": {"stem": DECIDE}}}


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def _row(conn, at, lane="code", purpose="work", total_s=1.0):
    conn.execute("INSERT INTO gateway_requests (at, alias, lane, served, purpose, total_s) VALUES (?,?,?,?,?,?)",
                 (at, f"sohot-{lane}", lane, CODE, purpose, total_s))
    conn.commit()


def _split(conn, now=NOW):
    return demand.hold_split(conn, PLAN, now)


def test_a_lane_with_work_in_this_hour_of_the_day_is_held_and_the_idle_one_released(conn):
    _row(conn, NOW - 3 * DAY + 600)
    got = _split(conn)
    assert got["held"] == [CODE] and got["released"] == [DECIDE] and got["hour"] == 10


def test_the_same_lane_is_released_in_an_hour_it_never_had_work(conn):
    _row(conn, NOW - 3 * DAY + 600)
    got = _split(conn, NOW + 3 * 3600)
    assert got["held"] == [] and got["released"] == sorted([CODE, DECIDE])


def test_history_older_than_the_lookback_does_not_hold(conn):
    _row(conn, NOW - (demand.HOLD_DAYS + 1) * DAY)
    assert _split(conn)["held"] == []


def test_a_lane_needs_the_minimum_requests_in_the_hour(conn, monkeypatch):
    monkeypatch.setattr(demand, "HOLD_MIN_REQUESTS", 2)
    _row(conn, NOW - 3 * DAY)
    assert _split(conn)["held"] == []
    _row(conn, NOW - 4 * DAY)
    assert _split(conn)["held"] == [CODE]


def test_eval_probe_watchdog_and_batch_requests_do_not_hold(conn):
    for p in ("eval", "smoke", "watchdog", "discover", "internal", "unknown"):
        _row(conn, NOW - 2 * DAY, lane="decide", purpose=p)
        _row(conn, NOW - 300, lane="decide", purpose=p)
    assert _split(conn)["held"] == []


def test_a_request_in_a_released_hour_holds_its_lane_again(conn):
    later = NOW + 3 * 3600
    assert _split(conn, later)["held"] == []
    _row(conn, later - 300, lane="decide")
    assert _split(conn, later)["held"] == [DECIDE]
    assert _split(conn, later + demand.LIVE_S + 60)["held"] == []


def test_a_long_request_still_running_holds_its_lane(conn):
    later = NOW + 3 * 3600
    _row(conn, later - 3600, total_s=3000.0)
    assert _split(conn, later)["held"] == [CODE]


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/demand.py:hold_split:except")
def test_unreadable_history_is_none(conn, monkeypatch):
    def unreadable(sql, *a, **k):
        raise RuntimeError("no such table: gateway_requests")

    monkeypatch.setattr(conn, "execute", unreadable)
    assert _split(conn) is None
    assert _split(conn) != {"held": [], "released": [], "hour": 10}, "no history is not the same as nothing held"


def test_a_stem_two_lanes_share_is_held_when_either_is_busy(conn):
    plan = {"lanes": {"code": {"stem": CODE}, "repo": {"stem": CODE}}}
    _row(conn, NOW - 3 * DAY, lane="repo")
    got = demand.hold_split(conn, plan, NOW)
    assert got["held"] == [CODE] and got["released"] == []


def _window(server, clock, now):
    return screen_window.idle_release(3600.0, "a screen", now=now, get=server.get, post=server.post,
                                      sleep=clock.sleep, clock=clock, say=lambda m: None)


def test_a_window_in_a_busy_hour_keeps_the_busy_lane_loaded_and_releases_the_idle_one(night):
    _asked(NOW - 3 * DAY, lane="code")
    server, clock = Server(), Clock()
    with _window(server, clock, NOW) as released:
        assert released == [DECIDE]
        assert server.status == {CODE: "loaded", DECIDE: "unloaded"}
    assert server.status == {CODE: "loaded", DECIDE: "loaded"}


def test_a_window_in_an_idle_hour_releases_both_though_batch_traffic_ran_minutes_ago(night):
    _asked(NOW - 3 * DAY + 4 * 3600, lane="code")
    _asked(NOW - 300, lane="code", purpose="discover")
    _asked(NOW - 300, lane="decide", purpose="smoke")
    server, clock = Server(), Clock()
    with _window(server, clock, NOW) as released:
        assert sorted(released) == sorted([CODE, DECIDE])
        assert set(server.status.values()) == {"unloaded"}
    assert set(server.status.values()) == {"loaded"}


def test_a_work_request_minutes_ago_keeps_the_whole_set_through_the_quiet_wait(night):
    _asked(NOW - 300, lane="code")
    server, clock = Server(), Clock()
    with _window(server, clock, NOW) as released:
        assert released == [] and server.calls == []


def test_a_window_refuses_when_every_pinned_lane_is_held(night):
    _asked(NOW - 3 * DAY, lane="code")
    _asked(NOW - 3 * DAY, lane="decide")
    server, clock = Server(), Clock()
    assert "nothing is pinned" in screen_window._grantable(3600.0, screen_window.hour_keep(now=NOW), server.get)[0]
    with _window(server, clock, NOW) as released:
        assert released == [] and server.calls == []


def test_unread_history_changes_nothing_in_the_window(night, monkeypatch):
    monkeypatch.setattr(demand, "hold_split", lambda *a, **k: None)
    assert screen_window.hour_keep({"x"}) == {"x"}


def test_the_serving_probe_marks_its_calls_as_smoke(monkeypatch):
    seen = SimpleNamespace(headers={})

    class Resp:
        headers = {"Content-Type": "application/json"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"

    def fake(req, timeout=None):
        seen.headers = {k.lower(): v for k, v in req.header_items()}
        return Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    serving_probe.Client("http://x/mcp")._post({}, 1.0)
    assert seen.headers[purpose.CALLER_HEADER] == purpose.SMOKE


@pytest.mark.parametrize("header,want", [({}, ""), ({"x-sohot-purpose": "smoke"}, "smoke"),
                                          ({"x-sohot-purpose": " SMOKE "}, "smoke"),
                                          ({"x-sohot-purpose": "eval"}, ""), ({"x-sohot-purpose": "work"}, "")])
def test_an_mcp_tool_call_runs_under_the_purpose_its_caller_claims(header, want):
    import asyncio

    from harness import mcp_server
    server = mcp_server._Server(name="t")

    @server.tool()
    def who() -> str:
        return purpose.current() + "|" + mcp_server._child_env().get(purpose.ENV, "")

    ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(headers=header)))
    got = asyncio.run(server.call_tool("who", {}, ctx)).content[0].text
    assert got == f"{want}|{want}" if want else got.startswith("|")


def test_a_call_with_no_http_request_is_unmarked():
    import asyncio

    from harness import mcp_server
    server = mcp_server._Server(name="t")

    @server.tool()
    def who() -> str:
        return "p=" + purpose.current()

    assert asyncio.run(server.call_tool("who", {}, None)).content[0].text == "p="


def test_a_screen_window_opened_directly_keeps_the_lane_busy_this_hour_of_the_day(night):
    now = time.time()
    _asked(now - 3 * DAY, lane="code")
    server, clock = Server(), Clock()
    with screen_window.opened(3600.0, "a screen", get=server.get, post=server.post, sleep=clock.sleep, clock=clock,
                              say=lambda m: None) as gone:
        assert gone == [DECIDE] and server.status[CODE] == "loaded"


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/screen_window.py:quiet_s:except")
def test_an_unreadable_request_history_is_zero_quiet_and_never_the_infinite_quiet_of_none_ran(night, monkeypatch, capsys):
    from harness import runs

    def broken(conn=None):
        raise RuntimeError("no store")

    assert screen_window.quiet_s(NOW) == float("inf"), "control: an empty history is infinitely quiet"
    monkeypatch.setattr(runs, "store", broken)
    assert screen_window.quiet_s(NOW) == 0.0
    assert "the interactive requests could not be read" in capsys.readouterr().err
    capsys.readouterr()
    assert screen_window.hour_keep({"x"}, NOW) == {"x"}
    assert "the hourly request history could not be read" in capsys.readouterr().err


def test_a_window_reads_the_hour_it_was_given_not_the_wall_clock(night, monkeypatch):
    """The window's own hour decides what it keeps; a wall clock in a busy hour must not leak in."""
    busy = NOW - 3 * DAY + 4 * 3600
    _asked(busy, lane="code")
    real = time.time
    monkeypatch.setattr(time, "time", lambda: busy + 3 * DAY + (real() - real()))
    server, clock = Server(), Clock()
    with _window(server, clock, NOW) as released:
        assert sorted(released) == sorted([CODE, DECIDE])
