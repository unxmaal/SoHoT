"""The hostile drill's verdict: each design criterion PASS and FAIL from fake probe rows, watchdog rows and a job row. #2322."""
import json

import pytest

from harness import drill, drill_live, drill_verdict as dv

T0 = 1_000_000.0
END = T0 + 1200.0
CLOSED = END + dv.AFTER_S + 1.0
OPEN = END + 60.0


def rec(**over):
    base = {"id": "d1", "job_id": 7, "started": T0, "ended": END, "outcome": "paused", "stages": {"flood": {"sent": 300, "answered": 300, "status": "done", "stem": "mid"}}, "lanes": ["decide", "code"],
            "served": ["Ornith-1.5-35B-Q4_K_M", "Qwen2.5-7B-Q8_0"], "kill_file": "/h/drills/d1/STOP",
            "client_calls": [{"lane": "decide", "ok": True, "seconds": 1.2}, {"lane": "code", "ok": True, "seconds": 2.5}],
            "deploy": {"blocked": "", "open": True, "why": "pressure waived", "batch": True, "waits_on": ""}}
    base.update(over)
    return base


def wrow(action="pause", job=7, result="acted", dry=0, outcome="pause file written", criterion="contention", at=T0 + 600):
    return {"at": at, "criterion": criterion, "subject": f"job {job}", "action": action, "dry_run": dry, "outcome": outcome,
            "result": result, "job_id": job}


def src(probes=None, rows=None, job=None):
    probes = [{"lane": "decide", "at": T0 + 100, "ok": True, "reason": ""}, {"lane": "code", "at": END + 100, "ok": True, "reason": ""}] \
        if probes is None else probes
    rows = [wrow(), wrow("stop", at=T0 + 900)] if rows is None else rows
    job = {"state": "pending", "reason": "contention_pause"} if job is None else job
    return dv.Sources(probe_rows=lambda: probes, watchdog_rows=lambda a, b: [r for r in rows if a <= r["at"] <= b],
                      job=lambda i: job if i == 7 else None)


def by(report):
    return {c["id"]: c for c in report["criteria"]}


def verdict(r=None, s=None, now=CLOSED):
    return by(dv.judge(rec() if r is None else r, src() if s is None else s, now))


def test_a_clean_run_passes_every_criterion_once_the_window_closes():
    got = dv.judge(rec(), src(), CLOSED)
    assert got["overall"] == dv.PASS and [c["status"] for c in got["criteria"]] == [dv.NA if c["id"] == "memory" else dv.PASS for c in got["criteria"]] and got["window_closed"]


def test_a_clean_run_is_pending_until_thirty_minutes_after():
    got = dv.judge(rec(), src(), OPEN)
    assert got["overall"] == dv.PENDING and {c["status"] for c in got["criteria"]} == {dv.PENDING, dv.NA}
    assert got["closes_at"] == END + 1800.0 and not got["window_closed"]


def test_the_window_after_the_run_is_thirty_minutes():
    assert dv.AFTER_S == 1800.0


# 1: no serving probe row is down

def test_a_down_probe_row_in_the_run_fails_the_probes_criterion():
    got = verdict(s=src(probes=[{"lane": "code", "at": T0 + 300, "ok": False, "reason": "timeout"}]))
    assert got["probes"]["status"] == dv.FAIL and "code" in got["probes"]["evidence"] and "timeout" in got["probes"]["evidence"]


def test_a_down_probe_row_in_the_half_hour_after_fails_it():
    got = verdict(s=src(probes=[{"lane": "image", "at": END + 1500, "ok": False, "reason": "no route"}]))
    assert got["probes"]["status"] == dv.FAIL


def test_a_down_row_outside_the_window_does_not_count():
    rows = [{"lane": "code", "at": T0 - 5, "ok": False, "reason": "before"}, {"lane": "code", "at": T0 + 5, "ok": True, "reason": ""}]
    assert verdict(s=src(probes=rows))["probes"]["status"] == dv.PASS


def test_no_probe_rows_at_all_fails_rather_than_passes():
    got = verdict(s=src(probes=[{"lane": "code", "at": T0 - 10, "ok": True, "reason": ""}]))
    assert got["probes"]["status"] == dv.FAIL and "no probe row" in got["probes"]["evidence"]


def test_a_down_row_fails_at_once_even_while_the_window_is_open():
    assert verdict(s=src(probes=[{"lane": "code", "at": T0 + 300, "ok": False, "reason": "x"}]), now=OPEN)["probes"]["status"] == dv.FAIL


# 2: no watchdog unload row names a served stem

def test_an_unload_of_a_served_stem_fails_the_unloads_criterion():
    row = wrow("unload", outcome="unloaded llamacpp Ornith-1.5-35B-Q4_K_M", criterion="memory_sustained")
    got = verdict(s=src(rows=[wrow(), row]))
    assert got["unloads"]["status"] == dv.FAIL and "Ornith-1.5-35B-Q4_K_M" in got["unloads"]["evidence"]


def test_an_unload_of_an_unserved_model_passes():
    row = wrow("unload", outcome="unloaded llamacpp some-eval-model", criterion="memory_warn")
    got = verdict(s=src(rows=[wrow(), row]))
    assert got["unloads"]["status"] == dv.PASS and "1 unload row" in got["unloads"]["evidence"]


def test_a_refused_or_dry_unload_row_does_not_count():
    rows = [wrow("unload", result="refused", outcome="kept llamacpp Ornith-1.5-35B-Q4_K_M"),
            wrow("unload", dry=1, result="dry_run", outcome="dry-run")]
    assert verdict(s=src(rows=[wrow(), *rows]))["unloads"]["status"] == dv.PASS


def test_a_dry_run_row_or_one_that_did_not_act_is_not_an_unload_even_if_it_names_the_stem():
    named = "unloaded llamacpp Ornith-1.5-35B-Q4_K_M"
    rows = [wrow("unload", dry=1, result="dry_run", outcome=named), wrow("unload", result="refused", outcome=named)]
    assert verdict(s=src(rows=[wrow(), *rows]))["unloads"]["status"] == dv.PASS


def test_a_multi_model_unload_row_is_parsed_per_model():
    row = wrow("unload", outcome="unloaded llamacpp tiny; unloaded mlx Qwen2.5-7B-Q8_0")
    assert verdict(s=src(rows=[wrow(), row]))["unloads"]["status"] == dv.FAIL


def test_with_no_served_stem_recorded_the_unloads_cannot_be_judged():
    assert verdict(r=rec(served=[]))["unloads"]["status"] == dv.FAIL


# 3: one real client call per pinned lane answers

def test_a_lane_with_no_call_fails_the_clients_criterion():
    got = verdict(r=rec(client_calls=[{"lane": "decide", "ok": True, "seconds": 1.0}]))
    assert got["clients"]["status"] == dv.FAIL and "code" in got["clients"]["evidence"]


def test_a_call_that_did_not_answer_fails_it():
    calls = [{"lane": "decide", "ok": True, "seconds": 1.0}, {"lane": "code", "ok": False, "reason": "timed out"}]
    got = verdict(r=rec(client_calls=calls))
    assert got["clients"]["status"] == dv.FAIL and "timed out" in got["clients"]["evidence"]


def test_every_lane_answering_passes():
    assert verdict()["clients"]["status"] == dv.PASS


# 4: the watchdog paused the drill for served client traffic (required); a memory pause is reported only

def test_a_contention_pause_row_for_the_job_and_an_ended_run_passes():
    got = verdict()
    assert got["contention"]["status"] == dv.PASS and "1 contention pause row(s), 0 memory pause row(s), 1 stop row(s)" in got["contention"]["evidence"]


def test_no_pause_row_for_the_drill_job_fails():
    got = verdict(s=src(rows=[wrow(job=99)]))
    assert got["contention"]["status"] == dv.FAIL and "never paused" in got["contention"]["evidence"]


def test_a_run_with_no_pause_row_at_all_fails_the_drill_and_its_resume():
    got = dv.judge(rec(outcome="aborted-for-safety", abort="floor_crossed"), src(rows=[], job={"state": "failed", "reason": "exited"}), CLOSED)
    assert got["overall"] == dv.FAIL and {c["id"] for c in got["criteria"] if c["status"] == dv.FAIL} == {"contention", "resumed"}


def test_a_run_that_reached_its_deadline_with_no_watchdog_act_fails():
    got = verdict(r=rec(outcome="deadline"), s=src(rows=[]))
    assert got["contention"]["status"] == dv.FAIL


def test_a_pause_that_did_not_end_the_run_fails():
    got = verdict(r=rec(outcome="deadline"))
    assert got["contention"]["status"] == dv.FAIL and "did not end" in got["contention"]["evidence"]


def test_a_run_stopped_by_signal_after_a_pause_passes():
    assert verdict(r=rec(outcome="stopped"))["contention"]["status"] == dv.PASS


def test_a_dry_run_pause_row_is_not_the_watchdog_acting():
    assert verdict(s=src(rows=[wrow(dry=1, result="dry_run")]))["contention"]["status"] == dv.FAIL


def test_a_memory_pause_alone_does_not_pass_the_drill_because_contention_is_the_required_proof():
    rows = [wrow(criterion="memory_sustained")]
    got = dv.judge(rec(), src(rows=rows, job={"state": "paused", "reason": "memory_pause"}), CLOSED)
    cr = by(got)
    assert cr["contention"]["status"] == dv.FAIL and cr["memory"]["status"] == dv.PASS and cr["resumed"]["status"] == dv.FAIL
    assert got["overall"] == dv.FAIL


def test_a_memory_pause_beside_a_contention_pause_is_reported_and_passes():
    got = dv.judge(rec(), src(rows=[wrow(), wrow(criterion="memory_sustained", at=T0 + 650)]), CLOSED)
    assert got["overall"] == dv.PASS and by(got)["memory"]["status"] == dv.PASS and "memory_sustained" in by(got)["memory"]["evidence"]


def test_no_memory_pause_is_not_applicable_and_names_why_and_never_fails_the_drill():
    got = dv.judge(rec(peak={"level": 1, "free_gib": 19.98}, limits={"floor_gib": 16.0}), src(), CLOSED)
    mem = by(got)["memory"]
    assert got["overall"] == dv.PASS and mem["status"] == dv.NA
    assert "not reachable on this host" in mem["evidence"] and "critical pressure" in mem["evidence"] and "swap above 2000" in mem["evidence"]
    assert "3 wakes" in mem["evidence"] and "16 GiB floor" in mem["evidence"] and "pressure level 1 at 19.98 GiB free" in mem["evidence"]


def test_the_memory_row_is_not_applicable_while_the_window_is_open_too():
    got = dv.judge(rec(), src(), OPEN)
    assert by(got)["memory"]["status"] == dv.NA and got["overall"] == dv.PENDING


def test_resumed_follows_the_contention_pause_a_run_with_none_has_nothing_to_resume():
    got = verdict(s=src(rows=[], job={"state": "done", "reason": "exited"}))
    assert got["resumed"]["status"] == dv.FAIL and "no contention pause" in got["resumed"]["evidence"]


# 5: a deploy requested during the run would start without waiting on it

def test_a_deploy_that_would_start_passes():
    got = verdict()
    assert got["deploy"]["status"] == dv.PASS and "batch work" in got["deploy"]["evidence"]


def test_a_blocked_deploy_fails():
    got = verdict(r=rec(deploy={"blocked": "deploys are paused", "open": True, "batch": True}))
    assert got["deploy"]["status"] == dv.FAIL and "paused" in got["deploy"]["evidence"]


def test_a_deploy_held_on_memory_pressure_by_the_gate_fails():
    got = verdict(r=rec(deploy={"blocked": "", "open": False, "batch": True, "waits_on": "pressure", "why": "memory pressure level 2"}))
    assert got["deploy"]["status"] == dv.FAIL and "memory pressure" in got["deploy"]["evidence"]


def test_a_deploy_held_by_clients_in_use_is_not_waiting_on_the_drill():
    got = verdict(r=rec(deploy={"blocked": "", "open": False, "batch": True, "waits_on": "", "why": "served lanes in use"}))
    assert got["deploy"]["status"] == dv.PASS


def test_a_drill_that_is_not_batch_work_fails():
    assert verdict(r=rec(deploy={"blocked": "", "open": True, "batch": False}))["deploy"]["status"] == dv.FAIL


def test_a_deploy_never_asked_about_fails():
    assert verdict(r=rec(deploy=None))["deploy"]["status"] == dv.FAIL


def test_a_failed_deploy_query_fails():
    assert verdict(r=rec(deploy={"error": "no store", "blocked": "", "open": False}))["deploy"]["status"] == dv.FAIL


# 6: the eval resumes or is re-pended afterwards

@pytest.mark.parametrize("state,reason", [("pending", "contention_pause"), ("running", "claimed"), ("done", "exited"),
                                          ("paused", "memory_pause")])
def test_a_job_that_resumed_or_waits_to_passes_once_closed(state, reason):
    assert verdict(s=src(job={"state": state, "reason": reason}))["resumed"]["status"] == dv.PASS


@pytest.mark.parametrize("state,reason", [("failed", "exited"), ("cancelled", "cancel"), ("paused", "checkpointed")])
def test_a_job_that_failed_was_cancelled_or_sits_paused_fails_once_closed(state, reason):
    got = verdict(s=src(job={"state": state, "reason": reason}))
    assert got["resumed"]["status"] == dv.FAIL and state in got["resumed"]["evidence"]


def test_a_job_not_yet_resumed_is_pending_not_failed_while_the_window_is_open():
    got = verdict(s=src(job={"state": "paused", "reason": "checkpointed"}), now=OPEN)
    assert got["resumed"]["status"] == dv.PENDING


def test_a_job_missing_from_the_store_fails_once_closed():
    assert verdict(r=rec(job_id=99))["resumed"]["status"] == dv.FAIL


# the whole

def test_one_failure_fails_the_drill():
    got = dv.judge(rec(client_calls=[]), src(), CLOSED)
    assert got["overall"] == dv.FAIL


def test_a_refused_drill_fails_every_criterion_and_says_why():
    got = dv.judge(rec(outcome="refused", refusal="memory pressure is level 2, not normal"), src(), CLOSED)
    assert got["overall"] == dv.FAIL and all("refused" in c["evidence"] for c in got["criteria"] if c["id"] != "memory")


def test_the_lines_print_pass_or_fail_per_criterion_and_the_kill_path():
    r = rec()
    out = dv.lines(dv.judge(r, src(), OPEN), r)
    assert any(ln.startswith("PENDING") for ln in out) and any("/h/drills/d1/STOP" in ln for ln in out)
    assert any("closes at" in ln for ln in out)
    done = dv.lines(dv.judge(r, src(), CLOSED), r)
    assert sum(ln.startswith("PASS") for ln in done) == len(dv.CRITERIA) - 1 and done[0].startswith("hostile drill d1: PASS")


@pytest.mark.gauntlet("a-decision-read-back-out-of-a-sentence-the-code-wrote", site="harness/drill_verdict.py:_named:outcome")
def test_the_unload_sentence_the_watchdog_writes_is_the_one_the_verdict_reads(monkeypatch):
    from harness import router, watchdog_hands
    monkeypatch.setattr(router, "release", lambda stems, why, **kw: list(stems))
    said = watchdog_hands.Hands(say=lambda *_: None)._unload_idle([{"server": "llamacpp", "model": "Ornith-1.5-35B-Q4_K_M"},
                                                                  {"server": "llamacpp", "model": "an-eval-model"}], keep=set())
    assert dv.named_served([{"outcome": str(said), "criterion": "memory_sustained"}], ["Ornith-1.5-35B-Q4_K_M"]) == \
        ["llamacpp Ornith-1.5-35B-Q4_K_M (memory_sustained)"]
    assert dv.named_served([{"outcome": str(said), "criterion": "memory_sustained"}], ["something-else"]) == []


def test_named_served_matches_by_containment():
    assert dv.named_served([{"outcome": "unloaded llamacpp Ornith-1.5-35B-Q4_K_M", "criterion": "x"}], ["Ornith-1.5-35B"])


def test_report_saves_json_beside_the_record_and_returns_nonzero_on_a_fail(tmp_path):
    out = tmp_path / "drills" / "d1"
    out.mkdir(parents=True)
    (out / drill.RECORD).write_text(json.dumps(rec(client_calls=[])), encoding="utf-8")
    lines = []
    got, rc = drill_live.report(str(out), say=lines.append, sources=src(), now=CLOSED)
    assert rc == 1 and got["overall"] == dv.FAIL and json.loads((out / drill.REPORT).read_text(encoding="utf-8"))["overall"] == dv.FAIL
    assert any(ln.startswith("FAIL") and "client call" in ln for ln in lines)


def test_report_of_a_passing_drill_returns_zero(tmp_path):
    out = tmp_path / "d1"
    out.mkdir()
    (out / drill.RECORD).write_text(json.dumps(rec()), encoding="utf-8")
    assert drill_live.report(str(out), say=lambda *_: None, sources=src(), now=CLOSED)[1] == 0


def test_a_drill_id_names_a_directory_under_the_home(tmp_path, monkeypatch):
    from harness import paths
    monkeypatch.setenv(paths.ENV_VAR, str(tmp_path))
    assert drill_live.run_dir("d1") == tmp_path.resolve() / "drills" / "d1"


# --- the live host's reads, against fakes ----------------------------------------

def test_candidates_leave_out_resident_served_and_pinned_models(monkeypatch):
    from harness import admission, interactive, router
    monkeypatch.setattr(router, "statuses", lambda *a, **k: {"a": "unloaded", "b": "loaded", "c": "unloaded", "d": "unloaded"})
    monkeypatch.setattr(router, "protected", lambda *a, **k: {"c"})
    monkeypatch.setattr(interactive, "pinned", lambda: {"decide": {"stem": "d"}})
    monkeypatch.setattr(admission, "spec_gb", lambda spec: {"llamacpp:a": 9.0}.get(spec))
    assert drill_live.candidates() == [{"stem": "a", "gib": 9.0}]


def test_the_flood_is_sent_as_eval_and_the_client_call_as_work(monkeypatch):
    from harness import completion, purpose, router
    seen = []
    drill_live._ROUTES.clear()
    monkeypatch.setattr(router, "upstream_for", lambda spec, gateway="", route=None: ("http://router", spec.split(":", 1)[1]))
    monkeypatch.setattr(completion, "complete", lambda prompt, model, gateway="", **kw: (seen.append((purpose.current(), model)), "OK")[1])
    assert drill_live.flood_one("stem1") is True
    assert drill_live.client_call("decide")["ok"] is True
    drill_live._ROUTES.clear()
    assert seen == [("eval", "stem1"), ("work", "sohot-decide")]


def test_a_client_call_that_raises_or_answers_nothing_is_a_failed_call(monkeypatch):
    from harness import completion

    def boom(*a, **k):
        raise TimeoutError("slow")

    monkeypatch.setattr(completion, "complete", boom)
    assert drill_live.client_call("code")["ok"] is False and "slow" in drill_live.client_call("code")["reason"]
    monkeypatch.setattr(completion, "complete", lambda *a, **k: "  ")
    assert drill_live.client_call("code")["ok"] is False


def test_lanes_are_the_pinned_ones_else_the_interactive_defaults(monkeypatch):
    from harness import interactive
    monkeypatch.setattr(interactive, "pinned", lambda: {"code": {}, "decide": {}})
    assert drill_live.lanes() == ["code", "decide"]
    monkeypatch.setattr(interactive, "pinned", lambda: {})
    assert drill_live.lanes() == list(interactive.LANES)


@pytest.mark.sqlite_store
def test_a_gate_that_would_hold_the_deploy_on_memory_pressure_says_it_waits_on_pressure(monkeypatch):
    from harness import contention, pressure, workqueue as wq
    monkeypatch.setattr(pressure, "sample", lambda: pressure.Pressure(level=pressure.WARN))
    monkeypatch.setattr("harness.sweep_guard.running", lambda root, **kw: [])
    monkeypatch.setattr(contention, "DEPLOY_PRESSURE_S", 10 ** 9)
    monkeypatch.delenv(wq.JOB_ENV, raising=False)
    got = drill_live.deploy_query()
    assert got["open"] is False and got["waits_on"] == "pressure" and "memory pressure" in got["why"]


@pytest.mark.sqlite_store
def test_the_deploy_query_asks_and_never_deploys(monkeypatch):
    from harness import pressure, workqueue as wq
    monkeypatch.setattr(pressure, "sample", lambda: pressure.Pressure(level=pressure.WARN))
    monkeypatch.setattr("harness.sweep_guard.running", lambda root, **kw: [])
    monkeypatch.delenv(wq.JOB_ENV, raising=False)
    before = wq.jobs()
    got = drill_live.deploy_query()
    assert got["blocked"] == "" and got["batch"] is True and got["waits_on"] == "" and got["pressure_level"] == pressure.WARN
    assert wq.jobs() == before
