"""The serving split's acceptance check runs offline, catches each planted fault, and judges a live drill from the same facts. #2532, #2322."""
import argparse
import json
import time

import pytest

from harness import capacity, drill, drill_live, drill_verdict as dv, serving_accept as sa
from harness.commands import drill as drill_cmd

T0 = 1_000_000.0
END = T0 + 1200.0
CLOSED = END + dv.AFTER_S + 1.0
LANES = ["code", "decide", "image"]


def rec(**over):
    base = {"id": "d1", "job_id": 7, "started": T0, "ended": END, "outcome": "paused", "lanes": ["decide"], "served": ["a"],
            "kill_file": "/h/STOP", "stages": {"flood": {"sent": 300, "answered": 300, "status": "done", "stem": "mid"}}, "client_calls": [{"lane": "decide", "ok": True, "seconds": 1.0}],
            "deploy": {"blocked": "", "open": True, "why": "w", "batch": True, "waits_on": ""}}
    return {**base, **over}


def probes(start=T0 - sa.BASELINE_S + 60, end=CLOSED, every=600.0, down=(), skip=()):
    rows, at = [], start
    while at <= end:
        for lane in LANES:
            if lane in skip:
                continue
            bad = any(l == lane and a <= at <= b for l, a, b in down)
            rows.append({"lane": lane, "at": at, "ok": not bad, "reason": "timed out" if bad else "", "seconds": 1.0})
        at += every
    return rows


FRESH = capacity.Reading(10, True, "fresh", 5.0)
UNITS = ["gateway", "interactive", "mcp", "tts", "watchdog"]
HOMES = {"serving": {"want": UNITS, "loaded": UNITS}, "eval": {"loaded": ["worker", "eval", "mlx", "watchdog"]}}


WATCHDOGS = {"eval": {"LH_WATCHDOG_ACT": "1", "LH_EVAL_SPLIT": "1"}, "serving": {"LH_WATCHDOG_ACT": "1"}}
ROUTES = {"eval": {"agent": {"spec": "s", "base": "http://x:1", "model": "m"}}, "serving": {"agent": {"spec": "s", "base": "http://x:1", "model": "m"}},
          "router": "http://x:2", "pinned": ["m"]}


def facts(rows=None, cap=FRESH, homes=HOMES, wd=None):
    rows = probes() if rows is None else rows
    wd = [{"at": T0 + 600, "criterion": "contention", "subject": "job 7", "action": a, "dry_run": 0, "outcome": "x", "result": "acted", "job_id": 7}
          for a in ("pause", "stop")] if wd is None else wd
    src = dv.Sources(probe_rows=lambda: rows, watchdog_rows=lambda a, b: wd, job=lambda i: {"state": "pending", "reason": "r"})
    return sa.Facts(probe_rows=lambda: rows, active_lanes=lambda: LANES, capacity=lambda now: cap, homes=lambda: homes, sources=src,
                    watchdogs=lambda: WATCHDOGS, routes=lambda: ROUTES)


def by(report):
    return {c["id"]: c for c in report["criteria"]}


def test_a_clean_run_on_a_machine_that_holds_passes_every_criterion():
    got = sa.judge(rec(), facts(), CLOSED)
    assert got["overall"] == dv.PASS and sa.failed(got) == []
    assert set(by(got)) >= {cid for cid, _ in sa.CRITERIA}


@pytest.mark.parametrize("brk", sorted(sa.BREAKS))
def test_the_offline_run_catches_each_planted_fault_by_name(tmp_path, brk):
    got, _ = sa.simulate(tmp_path, brk)
    assert got["overall"] == dv.FAIL and sa.BREAKS[brk] in sa.failed(got), sa.failed(got)


def test_the_offline_run_with_nothing_planted_passes_and_exits_0(tmp_path):
    got, _ = sa.simulate(tmp_path)
    assert got["overall"] == dv.PASS, [(c["id"], c["evidence"]) for c in got["criteria"] if c["status"] != dv.PASS]
    said = []
    _, rc = sa.run_simulation(None, str(tmp_path / "again"), say=said.append)
    assert rc == 0 and any("serving acceptance" in s for s in said)


def test_a_planted_fault_exits_1_and_an_unknown_one_is_refused(tmp_path):
    assert sa.run_simulation("probes", str(tmp_path), say=lambda *_: None)[1] == 1
    with pytest.raises(ValueError, match="unknown break"):
        sa.simulate(tmp_path, "nope")


def test_the_simulation_restores_the_flood_limits_it_narrowed(tmp_path):
    before = (drill.FLOOD_WORKERS, drill.FLOOD_MAX)
    sa.simulate(tmp_path)
    assert (drill.FLOOD_WORKERS, drill.FLOOD_MAX) == before


# --- baseline and lanes -------------------------------------------------------------------------

def test_the_baseline_fails_when_a_lane_was_down_in_the_hour_before(tmp_path):
    got = sa.judge(rec(), facts(probes(down=[("code", T0 - 2700, T0 - 1000)])), CLOSED)
    assert by(got)["baseline"]["status"] == dv.FAIL and "code" in by(got)["baseline"]["evidence"]


def test_the_baseline_fails_for_a_lane_with_no_row_at_all():
    got = sa.judge(rec(), facts(probes(skip=("decide",))), CLOSED)
    assert by(got)["baseline"]["status"] == dv.FAIL and "no probe row for decide" in by(got)["baseline"]["evidence"]


def test_the_hourly_image_lane_counts_its_row_from_just_over_an_hour_back():
    rows = [r for r in probes() if r["lane"] != "image"] + [{"lane": "image", "at": T0 - 3700, "ok": True, "reason": ""},
                                                            {"lane": "image", "at": T0 + 500, "ok": True, "reason": ""}]
    assert sa.judge(rec(), facts(rows), CLOSED)["overall"] == dv.PASS


def test_a_lane_down_during_the_run_fails_at_once_even_with_the_window_open():
    got = sa.judge(rec(), facts(probes(down=[("decide", T0 + 100, T0 + 700)])), END + 60)
    assert by(got)["lanes"]["status"] == dv.FAIL and "decide" in by(got)["lanes"]["evidence"]


def test_a_lane_with_no_row_in_the_window_is_pending_then_fails_once_it_closes():
    rows = probes(skip=("decide",), start=T0 - 60)
    rows += [r for r in probes() if r["lane"] == "decide" and r["at"] < T0]
    assert by(sa.judge(rec(), facts(rows), END + 60))["lanes"]["status"] == dv.PENDING
    closed = by(sa.judge(rec(), facts(rows), CLOSED))["lanes"]
    assert closed["status"] == dv.FAIL and "decide" in closed["evidence"]


def test_a_pass_waits_for_the_window_to_close():
    got = sa.judge(rec(), facts(), END + 60)
    assert got["overall"] == dv.PENDING and by(got)["lanes"]["status"] == dv.PENDING and by(got)["baseline"]["status"] == dv.PASS


def test_no_known_active_lane_fails_rather_than_passing_on_nothing():
    f = facts()
    f.active_lanes = lambda: []
    got = sa.judge(rec(), f, CLOSED)
    assert by(got)["baseline"]["status"] == dv.FAIL and by(got)["lanes"]["status"] == dv.FAIL


# --- capacity and homes -------------------------------------------------------------------------

def test_a_capacity_file_that_stopped_being_written_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(capacity, "path", lambda: tmp_path / "capacity.json")
    (tmp_path / "capacity.json").write_text(json.dumps({"written_at": CLOSED - 900, "leftover_bytes": 5}), encoding="utf-8")
    f = facts()
    f.capacity = lambda now: capacity.read(now)
    got = by(sa.judge(rec(), f, CLOSED))["capacity"]
    assert got["status"] == dv.FAIL and "stopped writing" in got["evidence"]
    (tmp_path / "capacity.json").write_text(json.dumps({"written_at": CLOSED - 20, "leftover_bytes": 5}), encoding="utf-8")
    assert by(sa.judge(rec(), f, CLOSED))["capacity"]["status"] == dv.PASS


def test_the_eval_home_still_holding_a_handed_over_unit_fails():
    homes = {**HOMES, "eval": {"loaded": ["worker", "mcp"]}}
    got = by(sa.judge(rec(), facts(homes=homes), CLOSED))["homes"]
    assert got["status"] == dv.FAIL and "mcp" in got["evidence"]


def test_a_serving_home_missing_a_unit_or_not_installed_fails():
    short = {**HOMES, "serving": {"want": UNITS, "loaded": UNITS[:-1]}}
    assert by(sa.judge(rec(), facts(homes=short), CLOSED))["homes"]["status"] == dv.FAIL
    none = {**HOMES, "serving": {"want": [], "loaded": []}}
    assert "not installed" in by(sa.judge(rec(), facts(homes=none), CLOSED))["homes"]["evidence"]


def test_a_drill_that_refused_to_start_fails_every_criterion():
    got = sa.judge(rec(outcome="refused", refusal="pressure is not normal"), facts(), CLOSED)
    assert got["overall"] == dv.FAIL and all(c["status"] == dv.FAIL for c in got["criteria"] if c["id"] != "memory")


# --- live pieces --------------------------------------------------------------------------------

def test_launchd_units_output_parses_to_want_and_loaded():
    assert sa.parse_units("want gateway\nwant mcp\nloaded gateway\ndisabled mcp\n") == {"want": ["gateway", "mcp"], "loaded": ["gateway"]}


def test_the_live_homes_ask_each_home_only_for_its_units_listing(tmp_path):
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw["env"]))
        return type("P", (), {"returncode": 0, "stdout": "want gateway\nloaded gateway\n"})()

    got = sa.live_homes(run=run, eval_home=tmp_path / "eval")
    assert got["serving"] == {"want": ["gateway"], "loaded": ["gateway"]}
    assert all(c[0][-1] == "units" for c in calls) and len(calls) == 2
    serving, evals = calls[0][1], calls[1][1]
    assert serving["LH_ROLE"] == "serving" and serving["LOCALHARNESS_HOME"] == f"{tmp_path / 'eval'}-serving"
    assert serving["LH_EVAL_HOME"] == str(tmp_path / "eval") and evals["LH_EVAL_SPLIT"] == "1" and "LH_ROLE" not in evals


def test_a_launchd_script_that_fails_leaves_the_home_unreadable_not_green(tmp_path):
    got = sa.live_homes(run=lambda *a, **k: type("P", (), {"returncode": 2, "stdout": ""})(), eval_home=tmp_path)
    assert got["serving"] == {"want": [], "loaded": []}


def test_judging_a_live_drill_saves_accept_json_beside_its_record(tmp_path, monkeypatch):
    monkeypatch.setattr(drill_live, "drills_dir", lambda: tmp_path)
    (tmp_path / "d1").mkdir()
    (tmp_path / "d1" / drill.RECORD).write_text(json.dumps(rec()), encoding="utf-8")
    said = []
    got, rc = sa.run_live("d1", say=said.append, facts=facts(), now=CLOSED)
    assert rc == 0 and got["overall"] == dv.PASS
    assert json.loads((tmp_path / "d1" / sa.ACCEPT).read_text(encoding="utf-8"))["overall"] == dv.PASS
    assert said[0].startswith("serving acceptance, hostile drill d1: PASS")
    bad = facts(probes(down=[("code", T0 + 10, T0 + 700)]))
    assert sa.run_live("d1", say=said.append, facts=bad, now=CLOSED)[1] == 1


def test_the_baseline_gate_names_the_command_that_queues_the_drill(monkeypatch, tmp_path):
    monkeypatch.setattr(drill_live, "drills_dir", lambda: tmp_path)
    now = time.time()
    rows = probes(start=now - 3000, end=now, every=300.0)
    assert sa.baseline_now(facts(rows), now)["ok"] is True
    assert sa.baseline_now(facts(probes(start=now - 3000, end=now, every=300.0, down=[("code", now - 1000, now - 50)])), now)["ok"] is False
    assert sa.queue_command("hostile-1") == f"soh jobs add --resource gpu -- uv run soh drill hostile --out {tmp_path / 'hostile-1'}"


def test_the_drill_command_registers_the_accept_modes():
    p = argparse.ArgumentParser()
    drill_cmd.add_parser(p.add_subparsers())
    a = p.parse_args(["drill", "accept", "simulate", "--break", "homes"])
    assert a.plant == "homes" and a.func is drill_cmd.cmd_accept_simulate
    assert p.parse_args(["drill", "accept", "judge", "d1"]).func is drill_cmd.cmd_accept_judge
    assert p.parse_args(["drill", "accept", "baseline"]).func is drill_cmd.cmd_accept_baseline


def test_the_simulate_command_exits_by_the_verdict(capsys):
    assert drill_cmd.cmd_accept_simulate(argparse.Namespace(plant="", out="")) == 0
    assert drill_cmd.cmd_accept_simulate(argparse.Namespace(plant="capacity", out="")) == 1
    assert drill_cmd.cmd_accept_simulate(argparse.Namespace(plant="nope", out="")) != 0
