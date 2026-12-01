"""Needs-you says so when discovery finishes cycle after cycle and decides nothing but `queued`. #2219."""
from __future__ import annotations

from harness import memory_store as ms
from harness import status_page as sp
from harness import status_view as sv
from tests.test_status_view_2078 import NOW, _gather, _tiles


def _cycles(n: int, *, after: float, state: str = "done"):
    conn = ms.connect()
    try:
        mid = ms.machine_row(conn) or ms.remember_machine(conn)
        for i in range(n):
            conn.execute("INSERT INTO jobs (title, kind, argv, state, created_at, finished_at, machine_id) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (f"discover measure (cycle {i})", "command", "[]", state, after + i, after + i + 1, mid))
        conn.execute("INSERT INTO jobs (title, kind, argv, state, created_at, finished_at, machine_id) "
                     "VALUES (?,?,?,?,?,?,?)", ("reverify decide: m", "command", "[]", "done", after, after + 1, mid))
        conn.commit()
    finally:
        conn.close()


def _verdict(outcome: str, at: float):
    conn = ms.connect()
    try:
        ms.record(conn, ms.Seen(name=f"org/{outcome}-4b", source="t", kind="weights", lane="decide", why="seeded"))
        ms.decide(conn, f"org/{outcome}-4b", outcome, tier="screen", detail="d")
        conn.execute("UPDATE verdicts SET decided_at = ? WHERE detail = 'd' AND outcome = ?", (at, outcome))
        conn.commit()
    finally:
        conn.close()


def test_cycles_with_only_queued_verdicts_raise_a_needs_you_line_and_a_red_tile(tmp_path):
    _verdict("declined", NOW - 40 * 3600)
    _verdict("queued", NOW - 600)
    _cycles(sp.NO_DECISION_CYCLES, after=NOW - 36 * 3600)
    r = _gather(tmp_path)
    assert r["discovery"]["spend"]["cycles_since"] == sp.NO_DECISION_CYCLES
    assert any(b.startswith("discovery decides nothing") and f"{sp.NO_DECISION_CYCLES} discovery cycle(s)" in b
               for b in r["banner"])
    state, head = _tiles(r)["discovery"]
    assert state == sv.BAD and head.startswith("no verdict in")


def test_a_decision_after_the_cycles_clears_it_and_fewer_cycles_never_raise_it(tmp_path):
    _verdict("declined", NOW - 40 * 3600)
    _cycles(sp.NO_DECISION_CYCLES - 1, after=NOW - 36 * 3600)
    r = _gather(tmp_path)
    assert not any(b.startswith("discovery decides nothing") for b in r["banner"])
    _cycles(5, after=NOW - 30 * 3600)
    _verdict("screened", NOW - 60)
    r = _gather(tmp_path)
    assert r["discovery"]["spend"]["cycles_since"] == 0
    assert not any(b.startswith("discovery decides nothing") for b in r["banner"])


def test_the_threshold_is_the_knob_and_a_store_that_could_not_be_read_never_raises_it():
    assert sp.decision_stalled({"cycles_since": sp.NO_DECISION_CYCLES})
    assert not sp.decision_stalled({"cycles_since": sp.NO_DECISION_CYCLES - 1})
    assert not sp.decision_stalled({"error": "store down"})


def test_a_verdict_another_machine_decided_is_not_this_machines_decision(tmp_path):
    _verdict("declined", NOW - 40 * 3600)
    _cycles(5, after=NOW - 36 * 3600)
    conn = ms.connect()
    try:
        other = conn.execute("INSERT INTO machines (fingerprint, hw_model, os, arch, memory_gb, first_seen, last_seen) "
                             "VALUES ('other/x', 'M', 'macOS', 'arm64', 8, 1, 1)").lastrowid
        conn.execute("UPDATE verdicts SET machine_id = ? WHERE outcome = 'declined'", (other,))
        conn.commit()
    finally:
        conn.close()
    assert sp.decisions(ms.connect())["last_decision_at"] is None


def test_cycles_another_machine_finished_are_not_this_machines(tmp_path):
    _cycles(3, after=NOW - 36 * 3600)
    conn = ms.connect()
    try:
        other = conn.execute("INSERT INTO machines (fingerprint, hw_model, os, arch, memory_gb, first_seen, last_seen) "
                             "VALUES ('other/y', 'M', 'macOS', 'arm64', 8, 1, 1)").lastrowid
        conn.execute("UPDATE jobs SET machine_id = ?", (other,))
        conn.commit()
    finally:
        conn.close()
    assert sp.decisions(ms.connect())["cycles_since"] == 0
