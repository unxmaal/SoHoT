"""A pinned stem already unloaded or asleep does not keep the screen window shut; a loading or unreadable one does. #2426."""
from __future__ import annotations

import pytest

from harness import interactive, screen_window
from tests.test_screen_window_2045 import CODE, DECIDE, GIB, URL, Clock, Server, _open, planted  # noqa: F401 - planted is a fixture

EXTRACT = "Qwen2.5-7B-Instruct-Q4_K_M"


@pytest.fixture
def three(planted):  # noqa: F811
    entry = lambda stem, gib: {"stem": stem, "bytes": int(gib * GIB), "served": f"llamacpp:{stem}", "ctx": 32768}  # noqa: E731
    interactive.write({"url": URL, "bytes": int(37.4 * GIB), "lanes": {
        "code": entry(CODE, 27.7), "extract": entry(EXTRACT, 4.6), "decide": entry(DECIDE, 5.1)}})
    server = Server()
    server.status = {CODE: "loaded", EXTRACT: "loaded", DECIDE: "loaded"}
    return server, Clock()


@pytest.mark.parametrize("state", ["unloaded", "sleeping"])
def test_a_stem_already_out_of_memory_lets_the_window_open_and_the_close_restores_all_three(three, state):
    server, clock = three
    server.status[DECIDE] = state
    with _open(server, clock):
        assert server.status[CODE] == server.status[EXTRACT] == "unloaded"
        assert interactive.windowed()
    assert set(server.status.values()) == {"loaded"}
    loaded = {m for p, m in server.calls if p == "/models/load"}
    assert loaded == {CODE, EXTRACT, DECIDE}
    assert not interactive.windowed()


@pytest.mark.parametrize("state", ["loading", None])
def test_a_loading_or_missing_stem_still_refuses_and_names_itself(three, state):
    server, clock = three
    if state is None:
        del server.status[DECIDE]
    else:
        server.status[DECIDE] = state
    with pytest.raises(screen_window.Refused, match=DECIDE):
        with _open(server, clock):
            pytest.fail("the window opened")
    assert not interactive.windowed() and not server.calls


def test_an_unreadable_status_still_refuses(three):
    server, clock = three

    def dead(path):
        raise OSError("down")
    server.get = dead
    with pytest.raises(screen_window.Refused, match="unreadable"):
        with _open(server, clock):
            pytest.fail("the window opened")


def test_the_refusal_before_a_fetch_names_the_blocking_stem(three):
    server, _ = three
    server.status[EXTRACT] = "loading"
    why = screen_window.refusal(900.0, get=server.get)
    assert EXTRACT in why and "loading" in why
    server.status[EXTRACT] = "unloaded"
    assert screen_window.refusal(900.0, get=server.get) == ""


def test_pins_back_is_true_only_when_every_pinned_stem_is_loaded(three):
    server, _ = three
    assert screen_window.all_loaded(get=server.get)
    server.status[DECIDE] = "unloaded"
    assert not screen_window.all_loaded(get=server.get), "a stem still out after the window is not back, though it no longer blocks a window"
    server.status[DECIDE] = "loading"
    assert not screen_window.all_loaded(get=server.get)
