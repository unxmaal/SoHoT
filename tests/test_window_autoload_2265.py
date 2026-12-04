"""A released stem a client request loaded back during the window counts as restored, and an unrestored alert names the window and the server's error. #2265."""
from __future__ import annotations

import pytest

from harness import interactive, screen_window
from test_window_restore_2093 import CODE, DECIDE, Clock, LaggingRouter, _open, planted  # noqa: F401


def test_a_stem_a_request_loaded_during_the_window_is_restored_without_waiting_or_alerting(planted):
    clock, said = Clock(), []
    server = LaggingRouter(clock)
    with _open(server, clock, said):
        server.status[DECIDE] = "loaded"
    assert clock.t < interactive.WARM_WAIT_S, "restore waited out its whole budget for a stem that was already up"
    assert server.status == {CODE: "loaded", DECIDE: "loaded"}
    assert ("/models/load", DECIDE) not in server.calls
    assert said[-1].strip() == f"window: restored {CODE}, {DECIDE}" and planted == []


def test_a_stem_still_resident_when_the_window_gave_up_is_not_counted_restored_by_the_stale_read(planted):
    clock, said = Clock(), []
    server = LaggingRouter(clock, lag_s=screen_window.DRAIN_S + 30.0)
    with pytest.raises(screen_window.Refused, match="stayed resident"):
        with _open(server, clock, said):
            pytest.fail("the window opened over a resident set")
    assert ("/models/load", CODE) in server.calls and said[-1].strip().startswith("window: restored")


def test_the_alert_names_the_event_it_followed_and_the_servers_own_error(planted):
    clock, said = Clock(), []
    server = LaggingRouter(clock, refuse={CODE})
    with pytest.raises(screen_window.Refused):
        with _open(server, clock, said):
            pass
    text = planted[0][1]["MONIT_DESCRIPTION"]
    assert text.startswith(f"{CODE} did not load back on the interactive server after a screen window for Qwen/Qwen-Image-2.1")
    assert f"{CODE} failed to load" in text
    assert any(f"{CODE} failed to load" in m for m in said if "NOT restored" in m)


def test_the_alert_names_the_routers_status_when_the_server_never_refused_the_load(planted):
    clock, said = Clock(), []
    server = LaggingRouter(clock)
    server.post = lambda path, body: server.calls.append((path, body["model"])) or (
        server.stopping.__setitem__(body["model"], clock()) if path == "/models/unload" else None)
    with pytest.raises(screen_window.Refused):
        with _open(server, clock, said):
            pass
    assert f"{CODE}: router status unloaded" in planted[0][1]["MONIT_DESCRIPTION"]
