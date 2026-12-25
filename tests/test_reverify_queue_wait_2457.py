"""A reverify job that waits only on the aged queue runs before reverify_pending_expiry; one blocked on memory still expires. #2457."""
import sys

from harness import reverify
from harness import workqueue as wq
from tests.test_reverify import NOW, _latest, check, conn, on, powered, queued, upgraded  # noqa: F401
from tests.test_waits_1765 import alerts  # noqa: F401

H = 3600.0
STEP = [sys.executable, "-c", "pass"]


def put(title, *, priority=0, at, **kw):
    job = wq.add(STEP, title=title, priority=priority, **kw)
    with wq._store() as c:
        c.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (at, int(job["id"])))
        c.commit()
    return job


def finish(job_id):
    with wq._store() as c:
        c.execute("UPDATE jobs SET state = ? WHERE id = ?", (wq.DONE, int(job_id)))
        c.commit()


def aged_queue(n=90):
    for i in range(n):
        put(f"video fill {i}", priority=-10, at=NOW - 60 * H + i)


def run_the_queue(conn, hours=80):
    """One job a tick, discovery requeueing a fresh p0 step each time; returns the hour the reverify ran, or None."""
    [mine] = queued(conn)
    for tick in range(hours):
        now = NOW + tick * H
        head = wq.ready(now=now)[0]
        if int(head["id"]) == int(mine["id"]):
            return tick
        finish(head["id"])
        put(f"discover step {tick}", at=now)
        check(conn, now=now)
    return None


def test_a_reverify_behind_aged_p_minus_10_fills_and_fresh_p0_steps_runs_before_it_expires(upgraded, alerts):
    conn = upgraded
    check(conn)
    [job] = queued(conn)
    with wq._store() as c:
        c.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (NOW, int(job["id"])))
        c.commit()
    aged_queue()
    ran = run_the_queue(conn)
    assert ran is not None and ran * H < reverify.PENDING_EXPIRY_S, "the queue held the reverify to its expiry"
    assert wq.get(job["id"])["reason"] != "expired" and alerts == []
    assert _latest(conn)["outcome"] == ""


def test_a_reverify_blocked_on_memory_still_expires_among_an_aged_queue(upgraded, alerts):
    conn = upgraded
    check(conn)
    [job] = queued(conn)
    with wq._store() as c:
        c.execute("UPDATE jobs SET created_at = ?, note = ? WHERE id = ?", (NOW, "waits for memory: needs 20.6 GiB", int(job["id"])))
        c.commit()
    aged_queue(5)
    assert check(conn, now=NOW + reverify.PENDING_EXPIRY_S - 1)["settled"] == []
    got = check(conn, now=NOW + reverify.PENDING_EXPIRY_S)["settled"]
    assert [s["outcome"] for s in got] == [reverify.UNRUN]
    assert (wq.get(job["id"])["state"], len(alerts)) == (wq.CANCELLED, 1)


def test_only_a_reverify_job_past_its_share_of_the_expiry_is_overdue():
    due = reverify.DUE_SHARE * reverify.PENDING_EXPIRY_S
    rv = put("reverify code", priority=-10, at=NOW, requested_by=reverify.REQUESTED_BY)
    other = put("fill", priority=-10, at=NOW)
    assert not wq.overdue(wq.get(rv["id"]), NOW + due - 1)
    assert wq.overdue(wq.get(rv["id"]), NOW + due)
    assert not wq.overdue(wq.get(other["id"]), NOW + 2 * due)


def test_an_overdue_reverify_goes_behind_a_client_job_but_ahead_of_aged_batch_work():
    now = NOW + reverify.PENDING_EXPIRY_S
    old = put("aged fill", priority=-10, at=NOW - 200 * H)
    rv = put("reverify code", priority=-10, at=NOW, requested_by=reverify.REQUESTED_BY)
    mcp = put("client job", priority=-10, at=now, requested_by="mcp")
    got = [j["title"] for j in wq.order([wq.get(j["id"]) for j in (old, rv, mcp)], now)]
    assert got == ["client job", "reverify code", "aged fill"]


def _due_reverify(**kw):
    due = reverify.DUE_SHARE * reverify.PENDING_EXPIRY_S
    return put("reverify code", priority=-10, at=NOW - due - H, requested_by=reverify.REQUESTED_BY, **kw), NOW


def test_an_overdue_reverify_that_never_started_still_outranks_aged_batch_work_2630():
    rv, now = _due_reverify()
    put("video fill", priority=-10, at=now - 200 * H)
    assert wq.order(wq.pending(now=now), now)[0]["id"] == rv["id"]


def test_an_overdue_reverify_that_ran_a_slice_does_not_outrank_a_waiting_p0_job_2630():
    rv, now = _due_reverify()
    with wq._store() as c:
        c.execute("UPDATE jobs SET rc = 75, finished_at = ? WHERE id = ?", (now - H, int(rv["id"])))
        c.commit()
    p0 = put("confirm code", priority=0, at=now - 4 * H)
    got = wq.order(wq.pending(now=now), now)
    assert wq.overdue(wq.get(rv["id"]), now) is False
    assert got[0]["id"] == p0["id"]
