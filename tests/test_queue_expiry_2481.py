"""#2481: a candidate ranked or fetched for more than 14 d on the funnel's clock leaves the fetch queue as a cut, never a verdict; its weights go first under disk pressure."""
import time

import pytest

from harness import cuts, disk, downloads, fetching, funnel, queue_value, screen
from harness import memory_store as ms
from harness.commands import screen as screen_cmd
from tests.test_harness_disk import world  # noqa: F401
from tests.test_harness_disk import make_repo

DAY = 86400.0
GIB = fetching.GIB


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr("harness.rank.serving", lambda *a, **k: set())
    monkeypatch.setattr("harness.rank.lanes_with_receipts", lambda *a, **k: set())
    monkeypatch.setattr(fetching, "requires", lambda name, conn=None: [])
    c = ms.connect()
    yield c
    c.close()


def _queued(conn, name, days, lane="code", gib=5.0):
    ms.record(conn, ms.Seen(name=name, source="t", url="", why="", relevance=0, kind="candidate",
                            registry=ms.HUGGINGFACE, lane=lane, resolved=name))
    ms.set_size(conn, name, int(gib * GIB))
    ms.decide(conn, name, "queued", tier="inspect", detail="fits", at=time.time() - days * DAY)


def _reopen(conn, name, days):
    ms.decide(conn, name, "queued", tier="inspect", detail="again", at=time.time() - days * DAY)
    conn.execute("UPDATE verdicts SET reopen_kind = 'retraction' WHERE id = (SELECT MAX(id) FROM verdicts)")
    conn.commit()


def _landed(conn, name, days):
    """The weights of `name` complete on disk `days` ago."""
    pid = conn.execute("SELECT id FROM proposals WHERE name = ?", (name,)).fetchone()[0]
    conn.execute("INSERT INTO downloads (repo, kind, path, file, state, proposal_id, origin, started_at, finished_at) "
                 "VALUES (?, 'hub', ?, '', 'complete', ?, 'fetch', ?, ?)",
                 (name, f"/w/{name}", pid, time.time() - days * DAY, time.time() - days * DAY))
    conn.commit()


@pytest.fixture
def on_disk(monkeypatch):
    held = set()
    monkeypatch.setattr(downloads, "have", lambda repo, conn=None, **k: repo in held)
    monkeypatch.setattr(fetching, "have", lambda repo, conn=None: repo in held)
    return held


def _verdicts(conn):
    return conn.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0]


def _names(conn):
    return {r["name"] for r in fetching.queued(conn)}


# ---- ranked: the fetch queue --------------------------------------------------------------------------

def test_a_ranked_candidate_waiting_15_days_leaves_the_fetch_queue_and_one_at_13_stays(conn, on_disk):
    _queued(conn, "old/Model-7B", 15)
    _queued(conn, "young/Model-7B", 13)
    assert _names(conn) == {"young/Model-7B"}
    assert fetching.row(conn, "old/Model-7B") is None
    assert fetching.row(conn, "young/Model-7B")["name"] == "young/Model-7B"


def test_leaving_the_queue_writes_no_verdict_and_no_prefilter_decline(conn, on_disk):
    _queued(conn, "old/Model-7B", 15)
    before = _verdicts(conn)
    assert _names(conn) == set()
    fetching.queued(conn, prefiltered=True)
    assert _verdicts(conn) == before
    assert conn.execute("SELECT state FROM proposals WHERE name = 'old/Model-7B'").fetchone()[0] == "queued"
    assert not conn.execute("SELECT 1 FROM verdicts WHERE outcome = 'declined'").fetchone()


def test_an_expired_ranked_candidate_is_never_fetched(conn, on_disk, monkeypatch):
    _queued(conn, "old/Model-7B", 15)
    _queued(conn, "young/Model-7B", 13)
    got = []
    monkeypatch.setattr(fetching, "download", lambda repo, **k: got.append(repo) or "/x")
    stale = {"name": "old/Model-7B", "resolved": "old/Model-7B", "lane": "code", "inspected": 1, "size_bytes": 5 * GIB}
    out = fetching.for_test(conn, stale, free=500 * GIB, floor=0)
    assert out["ok"] is False and "expired" in out["why"] and got == []
    plan = [{"name": n, "state": screen.WAITING} for n in ("old/Model-7B", "young/Model-7B")]
    assert [r["name"] for r in screen_cmd._todo(plan, conn)] == ["young/Model-7B"]


def test_a_reopen_resets_the_clock_so_the_candidate_stays(conn, on_disk):
    _queued(conn, "old/Model-7B", 20)
    assert _names(conn) == set()
    _reopen(conn, "old/Model-7B", 2)
    assert _names(conn) == {"old/Model-7B"}
    assert queue_value.record(conn) == {}


def test_a_newer_revision_of_an_expired_family_enters_the_queue(conn, on_disk):
    _queued(conn, "old/Model-7B", 15)
    queue_value.record(conn)
    _queued(conn, "old/Model-7B-v2", 0)
    assert _names(conn) == {"old/Model-7B-v2"}


# ---- fetched: the weights on disk ---------------------------------------------------------------------

def test_a_fetched_candidate_expires_14_days_after_its_weights_landed_not_after_its_queueing(conn, on_disk):
    _queued(conn, "old/Model-7B", 40)
    _queued(conn, "young/Model-7B", 40)
    _landed(conn, "old/Model-7B", 15)
    _landed(conn, "young/Model-7B", 13)
    on_disk.update({"old/Model-7B", "young/Model-7B"})
    got = {w["name"]: w["stage"] for w in queue_value.waiting(conn)}
    assert got == {"old/Model-7B": "fetched", "young/Model-7B": "fetched"}
    assert set(queue_value.expired(conn, stages=queue_value.STAGES)) == {"old/Model-7B"}


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/queue_value.py:waiting:downloads")
def test_a_landing_on_another_machine_or_an_unset_one_sets_the_fetched_clock_as_the_funnel_does(conn, on_disk):
    _queued(conn, "young/Model-7B", 40)
    _landed(conn, "young/Model-7B", 13)
    on_disk.add("young/Model-7B")
    other = conn.execute("INSERT INTO machines (fingerprint, first_seen, last_seen) VALUES ('other-box', 1, 1)").lastrowid
    for machine in (other, None):
        conn.execute("UPDATE downloads SET machine_id = ?", (machine,))
        assert queue_value.expired(conn, stages=queue_value.STAGES) == {}
        assert {r["name"]: r["expired"] for r in funnel.proposals(conn, top=1)} == {"young/Model-7B": False}


def test_a_reopen_resets_a_fetched_candidates_clock(conn, on_disk):
    _queued(conn, "old/Model-7B", 40)
    _landed(conn, "old/Model-7B", 15)
    on_disk.add("old/Model-7B")
    assert set(queue_value.expired(conn, stages=queue_value.STAGES)) == {"old/Model-7B"}
    _reopen(conn, "old/Model-7B", 1)
    assert queue_value.expired(conn, stages=queue_value.STAGES) == {}


def test_the_screen_leaves_an_expired_fetched_candidate_out(conn, on_disk):
    _queued(conn, "old/Model-7B", 40)
    _queued(conn, "young/Model-7B", 40)
    _landed(conn, "old/Model-7B", 15)
    _landed(conn, "young/Model-7B", 13)
    on_disk.update({"old/Model-7B", "young/Model-7B"})
    plan = [{"name": n, "state": screen.READY} for n in ("old/Model-7B", "young/Model-7B")]
    assert [r["name"] for r in screen_cmd._todo(plan, conn)] == ["young/Model-7B"]


def test_an_expired_fetched_candidates_weights_go_before_a_better_ranked_fresh_ones(world, monkeypatch):  # noqa: F811
    stale = make_repo(world.hub, "org/stale", size=4096)
    fresh = make_repo(world.hub, "org/fresh", size=4096)
    for n, days in (("org/stale", 20), ("org/fresh", 2)):
        _queued(world.conn, n, days, lane="image")
    world.conn.execute("UPDATE downloads SET finished_at = ?", (time.time() - 20 * DAY,))
    world.conn.execute("UPDATE downloads SET finished_at = ? WHERE repo = 'org/fresh'", (time.time() - 2 * DAY,))
    world.conn.commit()
    monkeypatch.setattr(disk, "queue_ranks", lambda i, c: {"org/fresh": 1, "org/stale": 0})
    real = disk.inventory
    keep = disk.keepers(world.conn, gateway_files=[world.gw], typed={"code": "q3-4b"}, adopted={})
    monkeypatch.setattr(disk, "inventory", lambda conn, *a, **k: real(conn, world.hub, world.gguf, keep))
    monkeypatch.setattr(downloads, "have", lambda repo, conn=None, **k: True)
    gone = disk.make_room(world.conn, 4000)
    assert [r["repo"] for r in gone] == ["org/stale"] and fresh.exists() and not stale.exists()


def test_under_no_pressure_an_expired_fetched_candidates_weights_stay(world, monkeypatch):  # noqa: F811
    stale = make_repo(world.hub, "org/stale", size=4096)
    _queued(world.conn, "org/stale", 20, lane="image")
    world.conn.execute("UPDATE downloads SET finished_at = ?", (time.time() - 20 * DAY,))
    world.conn.commit()
    real = disk.inventory
    keep = disk.keepers(world.conn, gateway_files=[world.gw], typed={"code": "q3-4b"}, adopted={})
    monkeypatch.setattr(disk, "inventory", lambda conn, *a, **k: real(conn, world.hub, world.gguf, keep))
    assert disk.make_room(world.conn, 0) == [] and stale.exists()


# ---- the cut and the funnel ---------------------------------------------------------------------------

def test_record_says_each_expiry_once_as_a_cut_with_its_stage_and_writes_no_verdict(conn, on_disk):
    _queued(conn, "ranked/Model-7B", 15)
    _queued(conn, "fetched/Model-7B", 40)
    _landed(conn, "fetched/Model-7B", 15)
    _queued(conn, "young/Model-7B", 13)
    on_disk.add("fetched/Model-7B")
    before = _verdicts(conn)
    assert set(queue_value.record(conn)) == {"ranked/Model-7B", "fetched/Model-7B"}
    queue_value.record(conn)
    got = {g["what"].split(":")[0]: g for g in conn.execute(f"SELECT knob, what FROM {cuts.TABLE}")}
    assert set(got) == {"ranked/Model-7B", "fetched/Model-7B"}
    assert all(g["knob"] == queue_value.EXPIRY_KNOB for g in got.values())
    assert got["ranked/Model-7B"]["what"].endswith("at ranked") and got["fetched/Model-7B"]["what"].endswith("at fetched")
    assert _verdicts(conn) == before


def test_the_funnel_flags_exactly_what_the_fetch_queue_leaves_out(conn, on_disk):
    _queued(conn, "old/Model-7B", 15)
    _queued(conn, "young/Model-7B", 13)
    _queued(conn, "fetched/Model-7B", 40)
    _landed(conn, "fetched/Model-7B", 15)
    on_disk.add("fetched/Model-7B")
    rows = {r["name"]: r for r in funnel.proposals(conn, top=1)}
    flagged = {n for n, r in rows.items() if r["expired"]}
    assert flagged == {"old/Model-7B", "fetched/Model-7B"}
    assert rows["old/Model-7B"]["reason"] == queue_value.EXPIRED
    assert _names(conn) == {"young/Model-7B"}
