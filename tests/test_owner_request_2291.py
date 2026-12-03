"""An owner-named model: tagged owner-requested, ranked first, kept apart in the yield, priced above the floor. #2291."""
from __future__ import annotations

import argparse
import time

import pytest

from harness import memory_store as ms
from harness import fetching, owner_request, pipeline_yield as py, power, runs
from harness.commands import discover
from tests.test_pipeline_yield_2163 import NOW, _download, _lanes, _measure, _proposal

REPO = "acme/Inkling-Mini"


def _owner(conn, repo=REPO, lane="code", **kw) -> int:
    return owner_request.request(conn, repo, lane, **kw)


def test_only_an_owner_request_tags_a_proposal():
    conn = ms.connect()
    try:
        ms.record(conn, ms.Seen(name="acme/swept", source="sweep", registry=ms.HUGGINGFACE))
        pid = _owner(conn)
        ms.record(conn, ms.Seen(name=REPO, source="sweep", registry=ms.HUGGINGFACE))
        assert owner_request.names(conn) == {REPO} and owner_request.ids(conn) == {pid}
    finally:
        conn.close()


def test_the_owner_goes_ahead_of_a_better_ranked_row_and_the_rest_keep_their_order():
    conn = ms.connect()
    try:
        _owner(conn)
        rows = [{"name": "a"}, {"name": REPO}, {"name": "b"}]
        assert [r["name"] for r in owner_request.first(rows, conn)] == [REPO, "a", "b"]
        assert owner_request.first(rows[:1], conn) == rows[:1]
    finally:
        conn.close()


def test_the_yield_keeps_the_owners_rows_out_of_the_lane_and_the_total():
    def plant(conn):
        _measure(conn, "code", 1, "measured")
        _measure(conn, "code", 3, "declined", event="worse")
        _download(conn, "code", 5)
        mine = _measure_owner(conn)
        _owner_download(conn, mine)

    def _measure_owner(conn):
        _measure(conn, "code", 4, "declined", event="worse")
        pid = conn.execute("SELECT proposal_id FROM verdicts ORDER BY id DESC LIMIT 1").fetchone()[0]
        conn.execute("UPDATE proposals SET name = ? WHERE id = ?", (REPO, pid))
        conn.execute("INSERT INTO sightings (proposal_id, source, seen_at) VALUES (?,?,?)", (pid, owner_request.SOURCE, NOW))
        return pid

    def _owner_download(conn, pid):
        _download(conn, "code", 7)
        conn.execute("UPDATE downloads SET proposal_id = ? WHERE bytes = ?", (pid, 7 << 30))

    conn = ms.connect()
    try:
        plant(conn)
        conn.commit()
        got = py.gather(conn, NOW, (7,))
    finally:
        conn.close()
    lanes = _lanes(got)
    mine = lanes[owner_request.label("code")]
    assert (lanes["code"]["gpu_hours"], lanes["code"]["gib"], lanes["code"]["decided"]) == (4.0, 5.0 + 7.0 - 7.0, 2)
    assert (mine["gpu_hours"], mine["gib"], mine["decided"]) == (4.0, 7.0, 1)
    assert got["windows"]["7"]["total"]["gpu_hours"] == 4.0
    assert "code (owner)" in "\n".join(py.render(got))


def _price(conn, incumbent_s=100.0, key=REPO):
    return power.challenger_seconds(conn, "code", key, incumbent="llamacpp:Big-35B-Q4", incumbent_s=incumbent_s,
                                    settings=None, machines=runs.here(conn))


def test_a_challenger_inspect_sized_is_priced_by_size_and_not_at_the_floor():
    conn = ms.connect()
    try:
        _owner(conn)
        assert _price(conn)[1] == "floor"
        conn.execute("UPDATE proposals SET size_bytes = ? WHERE name = ?", (10 << 30, REPO))
        conn.execute("INSERT INTO proposals (name, size_bytes, first_seen, last_seen) VALUES (?,?,?,?)",
                     ("llamacpp:Big-35B-Q4", 20 << 30, NOW, NOW))
        s, source, _ = _price(conn)
        assert source == "size ratio" and s == pytest.approx(50.0)
    finally:
        conn.close()


@pytest.mark.gauntlet("a-decision-read-back-out-of-a-sentence-the-code-wrote", site="harness/owner_request.py:active_b:why")
def test_stated_active_parameters_price_a_moe_below_its_size():
    conn = ms.connect()
    try:
        _owner(conn, active_b=3.4, total_b=26.4)
        assert owner_request.active_b(conn, REPO) == 3.4
        assert owner_request.active_b(conn, "x/Big-35B-A3B-GGUF") == 3.0
        s, source, basis = power.challenger_seconds(conn, "code", REPO, incumbent="x/Big-35B-A3B", incumbent_s=100.0,
                                                    settings=None, machines=runs.here(conn))
        assert source == "active parameters" and s == pytest.approx(100.0 * 3.4 / 3.0) and "3.4B active" in basis
    finally:
        conn.close()


SCOPE = "a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null"
TWO = "two-durable-writes-with-no-repair-for-the-gap"


@pytest.mark.gauntlet(SCOPE, site="harness/owner_request.py:names:sightings")
@pytest.mark.gauntlet(SCOPE, site="harness/owner_request.py:ids:sightings")
@pytest.mark.gauntlet(SCOPE, site="harness/owner_request.py:active_b:sightings")
@pytest.mark.gauntlet(SCOPE, site="harness/pipeline_yield.py:_owner_runs:verdicts")
def test_the_tag_is_the_stores_whoever_wrote_it_and_whichever_machine_ran_the_verdict():
    conn = ms.connect()
    try:
        pid = _owner(conn, active_b=3.4, total_b=26.4)
        conn.execute("UPDATE sightings SET machine_id = NULL WHERE proposal_id = ?", (pid,))
        conn.execute("INSERT INTO runs (path, lane, tier, recorded_at) VALUES (?,?,?,?)", ("/runs/x", "code", "screen", NOW))
        rid = conn.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1").fetchone()[0]
        conn.execute("INSERT INTO verdicts (proposal_id, tier, outcome, run_id, decided_at, machine_id) VALUES (?,?,?,?,?,NULL)",
                     (pid, "screen", "queued", rid, NOW))
        assert owner_request.names(conn) == {REPO} and owner_request.ids(conn) == {pid}
        assert owner_request.active_b(conn, REPO) == 3.4
        assert py._owner_runs(conn) == {rid}
    finally:
        conn.close()


@pytest.mark.gauntlet(TWO, site="harness/commands/loop.py:_loop_spend")
@pytest.mark.gauntlet(TWO, site="harness/commands/loop.py:_run_steps")
def test_a_try_stopped_after_the_tag_is_finished_by_asking_again(monkeypatch):
    def dies(a):
        raise RuntimeError("killed after the tag")

    monkeypatch.setattr(discover, "_report_inspect", dies)
    a = argparse.Namespace(try_repos=[REPO], lane="code", active_b=0.0, params_b=0.0, json=False)
    with pytest.raises(RuntimeError):
        discover._report_try(a)

    def inspect(a):
        conn = ms.connect()
        try:
            ms.decide(conn, REPO, "queued", tier=ms.INSPECT, size_bytes=1 << 30, reason="candidate", detail="fits")
        finally:
            conn.close()
        return 0

    monkeypatch.setattr(discover, "_report_inspect", inspect)
    assert discover._report_try(a) == 0
    conn = ms.connect()
    try:
        row = next(iter(fetching.queued(conn, name=REPO)))
        assert row["lane"] == "code" and owner_request.names(conn) == {REPO}
    finally:
        conn.close()


def test_try_files_the_repo_as_the_owners_inspects_it_and_names_where_it_stands(monkeypatch, capsys):
    seen = {}

    def inspect(a):
        conn = ms.connect()
        try:
            seen["tagged"] = owner_request.names(conn)
            ms.decide(conn, REPO, "queued", tier=ms.INSPECT, size_bytes=1 << 30, reason="candidate", detail="fits")
        finally:
            conn.close()
        seen["repos"] = a.repos
        return 0

    monkeypatch.setattr(discover, "_report_inspect", inspect)
    a = argparse.Namespace(try_repos=[REPO], lane="code", active_b=3.4, params_b=26.4, json=False)
    assert discover._report_try(a) == 0
    assert seen == {"tagged": {REPO}, "repos": [REPO]}
    out = capsys.readouterr().out
    assert f"{REPO}: queued as owner-requested in code" in out
    conn = ms.connect()
    try:
        assert owner_request.active_b(conn, REPO) == 3.4
    finally:
        conn.close()


def test_is_owner_request_reads_the_sighting_and_not_the_row():
    conn = ms.connect()
    try:
        _owner(conn)
        assert owner_request.is_owner_request({"name": REPO}, conn)
        assert not owner_request.is_owner_request({"name": "acme/swept", "owner_requested": True}, conn)
    finally:
        conn.close()
