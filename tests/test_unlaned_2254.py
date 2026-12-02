"""#2254: a queued proposal no lane names gets a lane or a recorded reason, and a second pass moves none."""
from __future__ import annotations

import json

import pytest

from harness import lanes, unlaned
from harness import memory_store as ms
from harness.commands import loop


def _seed(conn, name, registry=ms.HUGGINGFACE, description="", task="", tags=(), attaches="", kind="weights"):
    ms.record(conn, ms.Seen(name=name, source="t", resolved=name, kind=kind, registry=registry, why=description))
    conn.execute("UPDATE proposals SET description = ?, hf_task = ?, card_tags = ?, attaches_to = ? WHERE name = ?",
                 (description, task, json.dumps(list(tags)), attaches, name))
    ms.decide(conn, name, "queued", tier=ms.INSPECT, detail="fits", reason="candidate")


def _row(conn, name):
    return dict(conn.execute("SELECT lane, lane_source, state FROM proposals WHERE name = ?", (name,)).fetchone())


CASES = [
    ("ml-explore/mlx-lm", {"registry": "github", "kind": "repo", "description": "Run LLMs with MLX"}, "", "none:serving"),
    ("Blaizzy/mlx-vlm", {"registry": "github", "kind": "repo", "description": "inference and fine-tuning of Vision models"},
     "", "none:serving"),
    ("unslothai/unsloth", {"registry": "github", "kind": "repo", "description": "Local UI to train LLMs"}, "", "none:training"),
    ("mflux-community/mflux", {"registry": "github", "kind": "repo", "description": "generative image models"}, "", "none:tool"),
    ("tencent/Hy-MT2-1.8B", {"task": "translation"}, "", "none:task"),
    ("org/mystery", {}, "", "none:untyped"),
    ("org/some-lora", {"attaches": "lora"}, "", "none:attachment"),
    ("mlx-community/Qwen3.5-4B-6bit", {"tags": ["qwen3_5", "6-bit"]}, "code", "name"),
    ("mlx-community/Qwen3-VL-2B", {"tags": ["qwen3_vl"]}, "", "none:untyped"),
]


def test_every_queued_row_with_no_lane_is_given_a_lane_or_a_reason():
    conn = ms.connect()
    try:
        for name, kw, _, _ in CASES:
            _seed(conn, name, **kw)
        assert len(unlaned.open_rows(unlaned.queued(conn))) == len(CASES)
        moved = unlaned.apply(conn)
        assert len(moved) == len(CASES)
        for name, _, lane, source in CASES:
            got = _row(conn, name)
            assert (got["lane"], got["lane_source"]) == (lane, source), name
            assert got["state"] == "queued", "routing moves no state"
        assert unlaned.open_rows(unlaned.queued(conn)) == [], "none stays unlaned"
        assert unlaned.apply(conn) == [], "a second pass moves nothing"
    finally:
        conn.close()


def test_a_reason_is_never_a_lane_and_names_its_sentence():
    conn = ms.connect()
    try:
        _seed(conn, "ml-explore/mlx", registry="github", kind="repo", description="An array framework")
        unlaned.apply(conn)
        row = unlaned.queued(conn)[0]
        assert lanes.canonical(row["lane"]) == "" and unlaned.settled(row)
        assert "serving" in unlaned.reason(row)
        assert not lanes.known(row["lane_source"])
    finally:
        conn.close()


def test_a_later_card_lane_replaces_the_recorded_reason():
    conn = ms.connect()
    try:
        _seed(conn, "org/late", task="")
        unlaned.apply(conn)
        assert _row(conn, "org/late")["lane_source"] == "none:untyped"
        conn.execute("UPDATE proposals SET hf_task = 'text-generation' WHERE name = 'org/late'")
        assert unlaned.apply(conn) == [{"name": "org/late", "lane": "code", "source": "card", "was": "none:untyped"}]
        assert _row(conn, "org/late")["lane"] == "code"
    finally:
        conn.close()


def test_the_census_counts_what_would_become_of_each_open_row():
    conn = ms.connect()
    try:
        for name, kw, _, _ in CASES:
            _seed(conn, name, **kw)
        got = unlaned.census(conn)
        assert got["open"] == len(CASES) and got["by"]["code"] == 1 and got["by"]["none:serving"] == 2
        unlaned.apply(conn)
        assert unlaned.census(conn)["open"] == 0
    finally:
        conn.close()


@pytest.mark.parametrize("attr", ["_route_unlaned"])
def test_the_loop_runs_the_routing_with_its_other_inspect_repairs(attr):
    import argparse
    assert getattr(loop, attr) in [fn for fn, _ in loop._repairs(argparse.Namespace())]
