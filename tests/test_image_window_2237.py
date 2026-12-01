"""#2237: a memory-deferred image screen takes a window only once the interactive set sat idle; one that can never fit is declined."""
from __future__ import annotations

import time

import pytest
from test_idle_window_2087 import _asked  # noqa: F401 - a recorded interactive request
from test_refetch_2161 import _last, home  # noqa: F401 - the refetch fixtures of #2161
from test_screen_fetch_window_2127 import screening  # noqa: F401 - the screen with its fetch recorded
from test_screen_window_2045 import planted  # noqa: F401 - the Studio of #2045

from harness import memory, screen, screen_window
from harness import memory_store as ms
from harness.commands import screen as screen_cmd

NAME = "Org/Big-Image"


def _image(conn, need, monkeypatch, modality="image"):
    monkeypatch.setattr(memory, "need_gb", lambda *a, **k: need)
    monkeypatch.setattr(memory, "available_gb", lambda: 40.0)
    monkeypatch.setattr(memory, "cache_path", lambda repo: "/cache/x")
    monkeypatch.setattr(screen, "deadline_s", lambda candidate, modality=None: 2814.0)
    ms.record(conn, ms.Seen(name=NAME, source="t", kind="weights", lane=modality, why="seeded"))
    return screen_cmd._screen_one(None, conn, {"name": NAME, "candidate": f"hf-image:{NAME}", "modality": modality})


def test_a_deferred_image_row_opens_the_window_only_once_the_interactive_set_sat_idle(screening, monkeypatch):
    conn, fetched = screening
    _asked(time.time() - screen_window.IDLE_S / 2)
    assert _image(conn, 30.0, monkeypatch) == (False, "queued", None)
    assert fetched == [] and _last(conn, NAME)[1:3] == ("queued", "memory")
    _asked(time.time() - 2 * screen_window.IDLE_S, lane="code")
    conn.execute("DELETE FROM gateway_requests WHERE at > ?", (time.time() - screen_window.IDLE_S,))
    conn.commit()
    _image(conn, 30.0, monkeypatch)
    assert fetched == [NAME]


def test_a_deferred_text_row_still_takes_the_window_while_the_set_is_in_use(screening, monkeypatch):
    conn, fetched = screening
    _asked(time.time() - 60)
    _image(conn, 30.0, monkeypatch, modality="text")
    assert fetched == [NAME]


def test_the_idle_gate_is_for_the_modalities_named_in_idle_only(planted, monkeypatch):
    monkeypatch.setattr(memory, "available_gb", lambda: 40.0)
    _asked(time.time() - 60)
    assert screen_window.IDLE_ONLY == {"image"}
    assert not screen_window.wanted(30.0, modality="image") and screen_window.wanted(30.0, modality="text")
    assert screen_window.wanted(30.0)


def test_a_row_over_the_ceiling_less_the_reserve_and_vm_is_declined_not_queued(screening, monkeypatch):
    conn, fetched = screening
    assert memory.never_fits(48.1) == "" and "56.0 GiB can ever load" in memory.never_fits(60.0)
    assert _image(conn, 60.0, monkeypatch) == (False, "declined", None)
    assert fetched == []
    tier, outcome, reason, until = _last(conn, NAME)
    assert (tier, outcome, reason) == (ms.SCREEN, "declined", "machine") and until == "ceiling_gb:>81.8"
    got = conn.execute("SELECT v.detail FROM proposals p JOIN verdicts v ON v.id = p.state_verdict_id WHERE p.name = ?", (NAME,))
    assert "can ever load" in got.fetchone()[0]


@pytest.mark.parametrize("need", [None, 0, "ds4: unchecked"])
def test_an_unpriced_row_is_never_called_unfittable(planted, need):
    assert memory.never_fits(need) == ""
