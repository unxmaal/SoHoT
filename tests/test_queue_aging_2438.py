"""One queue with aging: priority plus wait time, a requeue to the back, a place kept through rc=75, the canary a dated job. #2438."""
import json
import sys
import time
import types
from datetime import datetime

import pytest

from evals import watch
from harness import canary, cli, paths, runs, status_page, status_buttons
from harness import job_state as js
from harness import memory_store as ms
from harness import paused_jobs, workqueue as wq

REAL_TURN = canary.turn
H = 3600.0
NOW = datetime(2026, 12, 9, 12, 0).timestamp()  # a Wednesday
GPU_JOB = ["uv", "run", "python", "-m", "evals.run", "--modality", "code", "--candidates", "llamacpp:Small-4B"]
STEP = [sys.executable, "-c", "pass"]


def put(argv, title, priority=0, waited_h=0.0, **kw):
    job = wq.add(argv, title=title, priority=priority, **kw)
    with wq._store() as c:
        c.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (NOW - waited_h * H, int(job["id"])))
        c.commit()
    return job


def finish(job_id):
    with wq._store() as c:
        c.execute("UPDATE jobs SET state = ? WHERE id = ?", (wq.DONE, int(job_id)))
        c.commit()


def test_a_waiting_p_minus_10_job_runs_within_a_bounded_number_of_steps_of_always_ready_discovery():
    waiting = put(GPU_JOB, "video fill", priority=-10)
    step_h, ran, now = 0.5, [], NOW
    put(STEP, "discover step", waited_h=0)
    bound = int(10 * wq.AGING_H / step_h) + 2
    for n in range(bound):
        head = wq.ready(now=now)[0]
        ran.append(head["title"])
        finish(head["id"])
        if head["title"] == "video fill":
            break
        now += step_h * H
        job = put(STEP, "discover step")
        with wq._store() as c:
            c.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (now, int(job["id"])))
            c.commit()
    assert "video fill" in ran, f"still waiting after {bound} steps: {ran[-3:]}"
    assert wq.get(waiting["id"])["state"] == wq.DONE


def test_a_job_that_has_waited_long_enough_outranks_a_fresh_one_and_ties_go_to_the_oldest():
    low = put(STEP, "low", priority=-10, waited_h=12 * wq.AGING_H + 1)
    fresh = put(STEP, "fresh", priority=0)
    old_tie = put(STEP, "old tie", priority=0, waited_h=3)
    new_tie = put(STEP, "new tie", priority=0, waited_h=2)
    got = [j["title"] for j in wq.ready(now=NOW)]
    assert got == ["low", "old tie", "new tie", "fresh"]
    assert {low["id"], fresh["id"], old_tie["id"], new_tie["id"]} == {j["id"] for j in wq.ready(now=NOW)}


def test_equal_effective_priority_goes_to_the_job_that_began_waiting_first_not_the_lower_id():
    put(STEP, "newer p0", priority=0, waited_h=1)
    put(STEP, "older p-1", priority=-1, waited_h=3)
    assert [j["title"] for j in wq.ready(now=NOW)] == ["older p-1", "newer p0"]


def test_a_requeued_discovery_step_goes_to_the_back_of_its_priority():
    put(STEP, "older p0", waited_h=1)
    step = put(STEP, "requeued step", waited_h=0)
    assert [j["title"] for j in wq.ready(now=NOW)] == ["older p0", "requeued step"] and step["priority"] == 0


def test_an_rc_75_item_end_keeps_its_place_ahead_of_a_job_queued_after_it(monkeypatch, tmp_path):
    monkeypatch.setattr(runs, "for_job", lambda c, i: {"path": str(tmp_path / "run")})
    first = put(GPU_JOB, "eval", waited_h=5)
    seen = []

    def popen(argv, cwd=None, stdout=None, stderr=None, env=None):
        seen.append(list(argv))
        if len(seen) == 1:
            put(STEP, "later job", waited_h=0)
            wq.item_ended(env)
            return types.SimpleNamespace(returncode=watch.PAUSED)
        return types.SimpleNamespace(returncode=0)
    wq.run_pending(popen=popen)
    assert seen[1][-1] == "--resume" and seen[2][-1] == "pass", seen
    assert wq.get(first["id"])["added"] == wq._iso(NOW - 5 * H)


def test_a_memory_paused_job_resumes_pending_with_its_age_so_it_is_retried_before_newer_work(monkeypatch, tmp_path):
    monkeypatch.setattr(runs, "for_job", lambda c, i: {"path": str(tmp_path / "run")})
    job = put(GPU_JOB, "paused eval", waited_h=8)
    put(STEP, "newer", waited_h=1)
    with wq._store() as c:
        js.move(c, int(job["id"]), js.PENDING, js.RUNNING, js.CLAIMED)
        js.move(c, int(job["id"]), js.RUNNING, js.PAUSED, js.MEMORY_PAUSE, "paused", finished_at=NOW)
        c.commit()
        got = paused_jobs.decide(c, wq.get(job["id"], c), NOW + 60, pressure=lambda: types.SimpleNamespace(alarming=False))
    assert got and got["state"] == js.PENDING
    assert [j["title"] for j in wq.ready(now=NOW + 60)] == ["paused eval", "newer"]


def test_the_canary_is_queued_once_as_a_job_dated_for_the_next_saturday_hour():
    due = canary.next_due(NOW)
    when = datetime.fromtimestamp(due)
    assert (when.weekday(), when.hour, when.minute) == (canary.WEEKDAY, canary.HOUR, 0) and due > NOW
    assert canary.next_due(due) - due == 7 * 24 * H
    job = canary.queue(now=NOW)
    assert job["requested_by"] == canary.SOURCE and job["state"] == wq.PENDING and job["argv"][-2:] == ["canary", "--run"]
    assert wq._epoch(job["not_before"]) == due and not wq.due(job, NOW)
    assert canary.queue(now=NOW) is None, "one canary waits at a time"
    assert [j["title"] for j in wq.ready(now=NOW)] == []
    assert [j["title"] for j in wq.ready(now=due + 1)] == ["weekly canary"]


def test_a_canary_job_is_not_queued_by_a_machine_that_is_not_the_scheduler(monkeypatch):
    monkeypatch.setattr(paths, "role", lambda: paths.SERVING)
    assert canary.queue(now=NOW) is None


def test_the_worker_queues_the_canary_on_its_turn_and_not_a_second_time(capsys):
    REAL_TURN(NOW)
    REAL_TURN(NOW)
    assert [j["title"] for j in wq.jobs()] == ["weekly canary"]
    assert capsys.readouterr().out.count("queued the weekly canary") == 1


def test_jobs_list_shows_each_pending_jobs_age_and_effective_priority(capsys, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    put(GPU_JOB, "video fill", priority=-10, waited_h=4)
    assert cli.main(["jobs", "list"]) == 0
    out = capsys.readouterr().out
    assert "p-10" in out and "waited 4.0h, effective -8.0" in out
    assert cli.main(["jobs", "list", "--json"]) == 0
    row = json.loads(capsys.readouterr().out.strip().splitlines()[-1])["jobs"][0]
    assert row["age_s"] == 4 * H and row["effective"] == -8.0


def test_the_status_page_waiting_rows_carry_age_and_effective_priority():
    put(GPU_JOB, "video fill", priority=-10, waited_h=4)
    conn = ms.connect()
    try:
        rows = status_page._waiting(conn, wq.pending(conn, NOW), NOW)
    finally:
        conn.close()
    assert rows[0]["age_s"] == 4 * H and rows[0]["effective"] == -8.0
    html = status_buttons.jobs({"queue": {"waiting": rows}}, "tok")
    assert "effective -8.0" in html and "Waiting 4 h" in html


def test_serve_gives_the_canary_its_turn_each_poll(monkeypatch):
    turns = []
    monkeypatch.setattr(canary, "turn", lambda now=None: turns.append(now))
    wq.serve(forever=False, gate_fn=lambda: (False, "closed"), clock=lambda: NOW)
    assert turns == [NOW]


def test_an_rc_75_job_retried_with_a_later_not_before_keeps_its_effective_priority():
    job = put(STEP, "refused video fill", priority=-10, waited_h=8 * 24)
    before = wq.effective(wq.get(job["id"]), NOW)
    with wq._store() as c:
        c.execute("UPDATE jobs SET rc = ?, not_before = ? WHERE id = ?", (watch.PAUSED, NOW - 2 * H, int(job["id"])))
        c.commit()
    got = wq.get(job["id"])
    assert wq.effective(got, NOW) == before and wq.age_s(got, NOW) == 8 * 24 * H


def test_a_refused_old_job_stays_ahead_of_work_queued_after_it_despite_its_retry_not_before():
    old = put(STEP, "refused old", priority=-10, waited_h=8 * 24)
    put(STEP, "newer", priority=-10, waited_h=2 * 24)
    with wq._store() as c:
        c.execute("UPDATE jobs SET rc = ?, not_before = ? WHERE id = ?", (watch.PAUSED, NOW - H, int(old["id"])))
        c.commit()
    assert [j["title"] for j in wq.ready(now=NOW)] == ["refused old", "newer"]


def test_a_dated_future_job_does_not_outrank_older_work_before_its_date_and_ages_from_its_date():
    old = put(STEP, "older work", waited_h=3)
    dated = put(STEP, "dated", priority=0, waited_h=10 * 24, not_before=NOW + 5 * H)
    assert [j["title"] for j in wq.ready(now=NOW)] == ["older work"]
    assert wq.effective(wq.get(dated["id"]), NOW) < wq.effective(wq.get(old["id"]), NOW)
    assert wq.age_s(wq.get(dated["id"]), NOW + 7 * H) == 2 * H
