"""A runtime release the trial held (every incumbent held) is a Needs-you item until the repo pins it. #2295."""
from __future__ import annotations

import pytest
from test_needs_you_2134 import NOW, cond, gather, keys

from harness import memory_store as ms
from harness import runtime_trials as rtt

PIN = rtt.repo_pin(rtt.RUNTIMES["mlx-vlm"])


@pytest.fixture
def conn():
    c = ms.connect()
    try:
        yield c
    finally:
        c.close()


def _row(conn, runtime, version, outcome, pinned="0.1.0"):
    conn.execute("INSERT INTO runtime_trials (runtime, version, pinned, channel, seen_at, outcome, detail, decided_at) "
                 "VALUES (?, ?, ?, 'pypi', ?, ?, ?, ?)", (runtime, version, pinned, NOW, outcome, f"{outcome} {version}", NOW))
    conn.commit()


def test_a_held_release_past_the_repo_pin_is_listed_and_one_at_or_below_it_is_not(conn):
    _row(conn, "mlx-vlm", PIN, rtt.HELD)
    assert rtt.held_for_move(conn) == []
    _row(conn, "mlx-vlm", "99.0.0", rtt.HELD)
    _row(conn, "mlx-lm", "99.0.0", rtt.KEPT)
    got = rtt.held_for_move(conn)
    assert [(g["runtime"], g["version"], g["pin"]) for g in got] == [("mlx-vlm", "99.0.0", PIN)]


def test_the_newest_held_release_stands_for_its_runtime(conn):
    _row(conn, "mlx-vlm", "98.0.0", rtt.HELD)
    _row(conn, "mlx-vlm", "99.0.0", rtt.HELD)
    assert [g["version"] for g in rtt.held_for_move(conn)] == ["99.0.0"]


def test_a_held_release_the_pin_has_not_reached_is_a_needs_you_item_that_clears_with_the_pin(conn, tmp_path):
    _row(conn, "mlx-vlm", "99.0.0", rtt.HELD)
    item = cond(gather(tmp_path), "runtime-pin-mlx-vlm")
    assert "99.0.0" in item["title"] and "MLX_VLM_PIN" in item["none"]
    conn.execute("DELETE FROM runtime_trials")
    conn.commit()
    assert "runtime-pin-mlx-vlm" not in keys(gather(tmp_path))


def test_the_repo_pins_the_release_the_trial_held():
    assert not rtt.newer("0.8.2", PIN)
