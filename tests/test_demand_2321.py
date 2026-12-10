"""#2321: `soh demand` counts real requests by local hour, what the reserve holds, and what it cost evals."""
import argparse
import os
import time

import pytest

from harness import demand, interactive, node_state, usage
from harness import job_state as js
from harness import memory_store as ms
from harness.commands import demand as demand_cmd

DAY = 86400.0


@pytest.fixture(autouse=True)
def utc():
    was = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if was is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = was
    time.tzset()


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def at(day, hour, minute=0):
    return time.mktime(time.strptime(f"2026-12-{day:02d} {hour:02d}:{minute:02d}", "%Y-%m-%d %H:%M"))


def req(when, alias="sohot-extract", purpose="work", err=""):
    return {"at": when, "alias": alias, "lane": usage.lane_of(alias), "served": "s", "spec": "s", "client": "c",
            "call_type": "acompletion", "stream": 0, "prompt_tokens": 1, "completion_tokens": 1, "ttft_s": None,
            "total_s": 1.0, "tool_calls": 0, "tool_calls_valid": 0, "finish_reason": "stop", "error_class": err,
            "error_code": "", "purpose": purpose}


def put(conn, *rows):
    usage.insert(conn, [(r, None) for r in rows])


def me(conn):
    return ms.remember_machine(conn)


def other(conn):
    return conn.execute("INSERT INTO machines (fingerprint, first_seen, last_seen) VALUES ('other-box', 0, 0)").lastrowid


def job(conn, by, started, finished, state="done", note="", machine=None, reason=""):
    conn.execute("INSERT INTO jobs (title, state, created_at, started_at, finished_at, requested_by, note, machine_id, reason) "
                 "VALUES ('t', ?, ?, ?, ?, ?, ?, ?, ?)",
                 (state, started - 600, started, finished, by, note, me(conn) if machine is None else machine, reason))
    conn.commit()


def test_only_work_counts_by_hour_weekday_and_lane(conn):
    put(conn, req(at(1, 9)), req(at(1, 9, 30), alias="sohot-extract@local"), req(at(2, 14), alias="sohot-code"),
        req(at(1, 3), purpose="eval"), req(at(1, 4), purpose="watchdog"))
    per = demand.by_hour(demand.work_rows(conn, at(1, 0)))
    assert per["hours"][9] == {"n": 2, "days": 1}
    assert per["hours"][14]["n"] == 1
    assert per["hours"][3] == {"n": 0, "days": 0} and per["hours"][4]["n"] == 0
    assert per["lanes"]["extract"]["n"] == 2 and per["lanes"]["extract"]["hours_used"] == 1
    assert per["lanes"]["code"]["top_hour"] == 14
    assert sum(per["wdays"].values()) == 3


def test_held_memory_against_hours_called():
    plan = {"lanes": {"code": {"bytes": 20 * 1024 ** 3, "stem": "M"}}}
    got = demand.held(plan, {"code": {"hours_used": 24}}, 240.0)[0]
    assert got["gib"] == 20 and got["idle_share"] == pytest.approx(0.9)
    assert got["gib_hours_idle"] == pytest.approx(20 * 216)
    assert demand.held(None, {}, 240.0) == []


def test_eval_cost_sums_waits_and_clips_holds(conn):
    now = at(10, 0)
    job(conn, "discover", at(9, 0), at(9, 1), note="waits for its node: node n memory pressure level 2, not normal")
    job(conn, "reverify", at(9, 5), at(9, 6), state="failed", reason="never_fits", note="refused: needs 25.2 GiB but at most 23.2 GiB is ever")
    conn.execute("INSERT INTO holds (kind, held_at, said, released_at, machine_id) VALUES ('gpu', ?, 'owner: busy', ?, ?)",
                 (now - 10 * DAY, now - 2 * DAY + 3600, me(conn)))
    conn.commit()
    got = demand.eval_cost(conn, now - 5 * DAY, now)
    assert got["kinds"]["waits: memory pressure"] == {"jobs": 1, "wait_h": pytest.approx(10 / 60)}
    assert got["kinds"]["refused: never fits"]["jobs"] == 1
    assert [h["hours"] for h in got["holds"]] == [pytest.approx(3 * 24 + 1)]
    assert got["eval_jobs"] == 2


def test_a_stale_job_with_no_finish_does_not_make_evals_look_always_on(conn):
    now = at(10, 0)
    job(conn, "reverify", now - 20 * DAY, None, state="failed")
    job(conn, "discover", now - 2 * DAY, now - 2 * DAY + 3600)
    assert demand._busy_share(conn, now - 4 * DAY, now) == pytest.approx(3600 / (4 * DAY))
    assert demand._evals_at(conn, now - DAY) == []


def test_pressure_episodes_pair_failed_with_succeeded():
    lines = ["[2026-12-01T10:00:00-0500] warning  : 'memory_pressure' status failed (1) -- level 2",
             "[2026-12-01T10:05:00-0500] warning  : 'memory_pressure' status failed (1) -- level 2",
             "[2026-12-01T10:30:00-0500] info     : 'memory_pressure' status succeeded (0) -- level 1",
             "[2026-12-01T11:00:00-0500] info     : 'disk' status succeeded"]
    got = demand.pressure_episodes(0, lines)
    assert len(got) == 1 and got[0]["end"] - got[0]["start"] == 1800
    assert demand.pressure_episodes(at(2, 0), lines) == []


def test_incidents_name_the_evals_running_and_merge_probe_runs(conn):
    now = at(10, 0)
    job(conn, "discover", at(9, 0), at(9, 3))
    for m in (0, 10, 20):
        conn.execute("INSERT INTO lane_probes (at, lane, outcome, machine_id) VALUES (?, 'code', 'down', ?)", (at(9, 1, m), me(conn)))
    conn.commit()
    put(conn, req(at(9, 2), err="CompletionError"), req(at(9, 2) + 30, purpose="eval"))
    got = demand.incidents(conn, at(8, 0), now, episodes=[])
    probe = next(i for i in got if "probe" in i["what"])
    assert "3 probes" in probe["detail"] and probe["evals"][0].startswith("discover#")
    failed = next(i for i in got if "work request failed" in i["what"])
    assert failed["eval_requests_60s"] == 1


def test_a_day_reconciles_with_a_direct_count(conn):
    put(conn, req(at(3, 7)), req(at(3, 10)), req(at(3, 10, 5)), req(at(3, 11), purpose="eval"), req(at(4, 0, 1)))
    got = demand.day_count(conn, "2026-12-03")
    direct = [r for r in conn.execute("SELECT at, purpose FROM gateway_requests").fetchall()
              if at(3, 0) <= r["at"] < at(4, 0) and r["purpose"] == "work"]
    assert got["n"] == len(direct) == 3 and got["by_hour"] == {7: 1, 10: 2}


def test_the_command_prints_each_section(conn, monkeypatch, capsys):
    put(conn, req(time.time() - 3600))
    monkeypatch.setattr(interactive, "read", lambda: {"bytes": 2 * 1024 ** 3, "budget_bytes": 4 * 1024 ** 3,
                                                      "lanes": {"extract": {"bytes": 2 * 1024 ** 3, "stem": "Q"}}})
    monkeypatch.setattr(demand, "pressure_episodes", lambda since, lines=None: [])
    assert demand_cmd.cmd_demand(argparse.Namespace(days=30, day="")) == 0
    err = capsys.readouterr().out
    for head in ("1. work requests by local hour", "2. memory held", "3. what the reserve cost evals", "4. serving incidents"):
        assert head in err
    assert os.environ["TZ"] == "UTC"


def test_an_episode_names_evals_that_ran_during_it_and_details_carry_no_paths(conn):
    now = at(10, 0)
    job(conn, "discover", at(9, 1), at(9, 2))
    conn.execute("INSERT INTO deploys (sha, started_at, outcome, detail, machine_id) VALUES ('s', ?, 'rolled_back', ?, ?)",
                 (at(9, 5), "install exited rc 1; store restored from /home/user/localharness/x", me(conn)))
    conn.commit()
    got = demand.incidents(conn, at(8, 0), now, episodes=[{"start": at(9, 0), "end": at(9, 3)}])
    pressure = next(i for i in got if "pressure" in i["what"])
    assert pressure["evals"] and pressure["evals"][0].startswith("discover#")
    deploy = next(i for i in got if i["what"].startswith("deploy"))
    assert "/home" not in deploy["detail"] and "<path>" in deploy["detail"]


SCOPE = "a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null"
PROSE = "a-decision-read-back-out-of-a-sentence-the-code-wrote"


def _plant_other(conn, now):
    o = other(conn)
    job(conn, "discover", at(9, 0), at(9, 3), machine=o)
    job(conn, "discover", at(9, 0), at(9, 3), note=js.waiting(js.WAITS_NODE, "node n busy"), machine=o)
    conn.execute("INSERT INTO holds (kind, held_at, said, released_at, machine_id) VALUES ('gpu', ?, 'x', ?, ?)", (at(9, 0), at(9, 3), o))
    conn.execute("INSERT INTO lane_probes (at, lane, outcome, machine_id) VALUES (?, 'code', 'down', ?)", (at(9, 1), o))
    conn.execute("INSERT INTO deploys (sha, started_at, outcome, detail, machine_id) VALUES ('s', ?, 'failed', 'd', ?)", (at(9, 1), o))
    conn.execute("INSERT INTO watchdog_actions (at, machine_id, criterion, subject, action, dry_run, result, outcome) "
                 "VALUES (?, ?, 'memory_warn', 'model m', 'unload', 0, 'acted', 'unloaded m')", (at(9, 1), o))
    conn.commit()


@pytest.mark.gauntlet(SCOPE, site="harness/demand.py:eval_cost:jobs")
@pytest.mark.gauntlet(SCOPE, site="harness/demand.py:eval_cost:holds")
def test_another_machines_jobs_and_holds_are_not_this_machines_eval_cost(conn):
    now = at(10, 0)
    me(conn)
    _plant_other(conn, now)
    assert demand._busy_share(conn, at(8, 0), now) == 0.0
    assert demand._evals_during(conn, at(9, 0), at(9, 3)) == []
    got = demand.eval_cost(conn, at(8, 0), now)
    assert got["kinds"] == {} and got["holds"] == [] and got["eval_jobs"] == 0
    job(conn, "discover", at(9, 0), at(9, 3))
    assert len(demand._evals_during(conn, at(9, 0), at(9, 3))) == 1


@pytest.mark.gauntlet(SCOPE, site="harness/demand.py:incidents:lane_probes")
@pytest.mark.gauntlet(SCOPE, site="harness/demand.py:incidents:deploys")
@pytest.mark.gauntlet(SCOPE, site="harness/demand.py:incidents:watchdog_actions")
def test_another_machines_probes_deploys_and_unloads_are_not_this_machines_incidents(conn):
    me(conn)
    _plant_other(conn, at(10, 0))
    assert demand.incidents(conn, at(8, 0), at(10, 0), episodes=[]) == []
    conn.execute("INSERT INTO deploys (sha, started_at, outcome, detail, machine_id) VALUES ('s', ?, 'failed', 'd', ?)", (at(9, 2), me(conn)))
    conn.commit()
    assert [i["what"] for i in demand.incidents(conn, at(8, 0), at(10, 0), episodes=[])] == ["deploy failed"]


@pytest.mark.gauntlet(PROSE, site="harness/demand.py:eval_cost:note")
def test_a_wait_or_refusal_is_read_from_its_constant_or_reason_not_from_the_words_written(conn, monkeypatch):
    monkeypatch.setattr(js, "WAITS_MEMORY", "held back for memory")
    monkeypatch.setattr(js, "WAITS_NODE", "held back by its node")
    monkeypatch.setattr(node_state, "PRESSURE", "memory squeeze")
    now = at(10, 0)
    job(conn, "discover", at(9, 0), at(9, 1), note=js.waiting(js.WAITS_NODE, f"node n {node_state.PRESSURE} level 2"))
    job(conn, "discover", at(9, 0), at(9, 1), note=js.waiting(js.WAITS_NODE, "node n busy"))
    job(conn, "discover", at(9, 0), at(9, 1), note=js.waiting(js.WAITS_MEMORY, "needs 9 GiB"))
    job(conn, "reverify", at(9, 5), at(9, 6), state="failed", reason="never_fits", note="reworded entirely")
    job(conn, "reverify", at(9, 5), at(9, 6), state="failed", reason="exited", note="refused: not a never-fits")
    got = demand.eval_cost(conn, at(8, 0), now)["kinds"]
    assert {k: v["jobs"] for k, v in got.items()} == {"waits: memory pressure": 1, "waits: node busy": 1,
                                                       "waits for memory": 1, "refused: never fits": 1}


def test_an_unload_is_read_from_the_watchdogs_action_and_result_not_from_its_sentence(conn):
    m = me(conn)
    for result, action, said in (("acted", "unload", "reworded: gave back m"), ("refused", "unload", "unloaded m"),
                                 ("acted", "note", "unloaded m")):
        conn.execute("INSERT INTO watchdog_actions (at, machine_id, criterion, subject, action, dry_run, result, outcome) "
                     "VALUES (?, ?, 'memory_warn', 'model m', ?, 0, ?, ?)", (at(9, 1), m, action, result, said))
    conn.commit()
    got = demand.incidents(conn, at(8, 0), at(10, 0), episodes=[])
    assert [i["detail"] for i in got] == ["reworded: gave back m"]
