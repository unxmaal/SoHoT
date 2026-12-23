"""The plan-edit-test workflow as a harness candidate: declared, paired against current, crossed, never a lane default. #2509 slice 3."""
from __future__ import annotations

import dataclasses
import threading

import pytest

from evals import run
from evals.core import load_cases
from evals.runners.agent import AgentRunner
from evals.runners.base import RunnerError
from evals.runners.harness import HarnessRunner
from harness import adopt, harnesses, methods, nonmodel_share, paired, reasons, winners
from harness import memory_store as ms
from harness.commands import loop
from tests.test_agent_lane import CASES, Fake, case
from tests.test_harnesses_2509 import PASS

PLAN = {"content": "1. list_dir 2. read_file config/production.ini 3. answer"}
SERVICE_PORT = "agent-read-service-port"
GOOD = {"name": "w", "source": "in-repo", "pin": "1", "lanes": ["agent"], "runner": "workflow",
        "workflow": {"plan": "Plan this.\n{task}", "act": "{task}\n{plan}"}}


def declared():
    return harnesses.of("plan-edit-test:fake")


def workflow(base):
    return HarnessRunner(base, declared(), harnesses.IMPLEMENTATIONS["workflow"](declared()))


def current(base):
    return HarnessRunner(base, harnesses.of("current:fake"), harnesses.Identity())


def exam(wrap, scripts, count=7):
    """Rows for the first `count` agent cases, each on its own scripted gateway; returns (rows, the gateways' requests)."""
    cases = [case(SERVICE_PORT)] + [c for c in load_cases(CASES) if c.id != SERVICE_PORT][:count - 1]
    rows, seen, servers = [], [], []
    try:
        for c in cases:
            s = Fake(scripts if c.id == SERVICE_PORT else [])
            threading.Thread(target=s.serve_forever, daemon=True).start()
            servers.append(s)
            rows.append(dataclasses.asdict(wrap(AgentRunner(s.url, "fake")).run(c)))
            seen.append(s.seen)
    finally:
        for s in servers:
            s.shutdown()
    return rows, seen


def test_the_workflow_is_declared_in_repo_for_the_agent_lane_and_crossed():
    d = declared()
    assert (d.source, d.pin, d.lanes, d.runner, d.cross, d.control) == ("in-repo", "1", ("agent",), "workflow", True, False)
    assert not methods.runs_in("plan-edit-test:fake", "repo") and methods.runs_in("plan-edit-test:fake", "agent")
    assert {x.name for x in harnesses.load() if x.cross} == {"current", "mini-swe-agent", "plan-edit-test", "gptme", "verify-first"}


@pytest.mark.parametrize("change", [{"workflow": {}}, {"workflow": {"plan": "{task}"}},
                                    {"workflow": {"plan": "{task}", "act": "{task}"}},
                                    {"workflow": {"plan": "{task} {plan}", "act": "{task}\n{plan}"}},
                                    {"workflow": {"plan": "{task}", "act": "{task}\n{plan} {extra}"}},
                                    {"lanes": ["agent", "repo"]}, {"source": "https://example.org/w"}])
def test_a_workflow_that_would_not_run_is_refused(change):
    with pytest.raises(ValueError):
        harnesses.from_row({**GOOD, **change})
    assert harnesses.from_row(GOOD).workflow["act"] == "{task}\n{plan}"


def test_the_plan_is_a_tool_less_call_and_the_loop_is_told_to_follow_it():
    rows, seen = exam(workflow, [PLAN, *PASS])
    first = seen[0]
    assert "tools" not in first[0] and "Before acting" in first[0]["messages"][0]["content"]
    assert all("tools" in p for p in first[1:])
    told = first[1]["messages"][-1]["content"]
    assert PLAN["content"] in told and "run the check the plan names" in told
    assert rows[0]["passed"] and rows[0]["candidate"] == "plan-edit-test/fake"


def test_the_plans_tokens_are_counted_in_the_cost_with_the_loops():
    rows, _ = exam(workflow, [PLAN, *PASS])
    m = rows[0]["metrics"]
    assert m["workflow_plan_tokens"] == 110 and m["harness_local_tokens"] == 440 and m["harness_cloud_tokens"] == 0
    assert m["harness_tool_calls"] == 2 and m["prompt_tokens"] == 300


def test_a_plan_the_gateway_cannot_give_raises_the_runner_error_the_eval_loop_turns_into_a_failed_row():
    from harness import completion

    def refuses(*a, **kw):
        raise completion.CompletionError("timed out after 5s", reasons.TIMEOUT)

    def empty(*a, **kw):
        return completion.Completion(text="  ")

    for chat, cls in ((refuses, reasons.TIMEOUT), (empty, reasons.CONTENT_FAILED)):
        with pytest.raises(RunnerError, match="planning call") as got:
            workflow(AgentRunner("http://127.0.0.1:9", "fake", chat=chat)).run(case(SERVICE_PORT))
        assert got.value.failure_class == cls


def test_the_workflow_pairs_against_current_and_current_against_bare_is_identical():
    bare, _ = exam(lambda r: r, [*PASS])
    cur, _ = exam(current, [*PASS])
    assert paired.pair(bare, cur).verdict == "identical"
    flat, _ = exam(current, [])
    plan, _ = exam(workflow, [PLAN, *PASS])
    assert not flat[0]["passed"] and plan[0]["passed"]
    cell = paired.pair(flat, plan)
    assert (cell.gained, cell.lost, cell.discordant) == (1, 0, 1) and cell.verdict != "identical"
    same, _ = exam(workflow, [PLAN, *PASS])
    assert paired.pair(plan, same).verdict == "identical"


def test_build_runner_builds_the_workflow_over_the_lanes_runner():
    r = run.build_runner("plan-edit-test:fake", "http://127.0.0.1:9", None, modality="agent")
    assert isinstance(r, HarnessRunner) and isinstance(r.base, AgentRunner) and r.candidate == "plan-edit-test/fake"
    assert {c.modality for c in run.cases_for("plan-edit-test:fake", load_cases(CASES))} == {"agent"}


def test_the_loop_crosses_the_harnesses_over_the_agent_and_repo_incumbents(monkeypatch):
    monkeypatch.setattr(winners, "typed", lambda: {"agent": "q3-4b", "repo": "q3-4b"})
    conn = ms.connect()
    try:
        got = {(lane, spec) for lane, spec, _ in loop._cross_methods(conn)}
        queued = {r["name"]: r for r in ms.judgeable(conn, limit=1000)}
    finally:
        conn.close()
    assert {("agent", "plan-edit-test:q3-4b"), ("agent", "mini-swe-agent:q3-4b"), ("agent", "current:q3-4b"),
            ("repo", "current:q3-4b")} <= got
    assert ("repo", "plan-edit-test:q3-4b") not in got
    assert queued["plan-edit-test:q3-4b"]["lane"] == "agent"


def test_a_harness_takes_the_reserved_share_ahead_of_models_labelled_as_one():
    rows = [{"name": "org/Model-7B-GGUF", "lane": "agent"}, {"name": "plan-edit-test:q3-4b", "lane": "agent"}]
    plan = nonmodel_share.reserve(rows, 180 * 60.0, lambda row: 30.0)
    assert [r["name"] for r in plan.queue][0] == "plan-edit-test:q3-4b"
    assert [(r["name"], kind) for r, kind, _ in plan.reserved] == [("plan-edit-test:q3-4b", "harness")]
    assert nonmodel_share.kind_of({"name": "best-of:3:q3-4b"}) == "method"


def test_a_harness_is_never_a_lane_default_and_a_win_is_recorded_not_adopted():
    assert not winners.can_default("agent", "plan-edit-test:q3-4b") and winners.can_default("agent", "q3-4b")
    conn = ms.connect()
    try:
        v = adopt.Verdict("agent", "q3-4b", "plan-edit-test/q3-4b", True, "beats q3-4b on the lane's metric, 6 gained against 0 lost, p=0.03")
        adopt.record(conn, v, spec="plan-edit-test:q3-4b")
        assert "agent" not in adopt.current(conn)
        row = conn.execute("SELECT outcome, detail FROM verdicts ORDER BY id DESC").fetchone()
        assert row["outcome"] == "declined" and "never a lane default" in row["detail"] and "6 gained" in row["detail"]
        assert adopt._harness_guard(v, "q3-4b") is v
        lost = dataclasses.replace(v, adopt=False)
        assert adopt._harness_guard(lost, "plan-edit-test:q3-4b") is lost
    finally:
        conn.close()


def test_a_crossed_harness_reaches_the_screen_as_ready_and_in_the_reserved_share(monkeypatch, store_conn):
    from harness import rank, screen
    monkeypatch.setattr(winners, "typed", lambda: {"agent": "q3-4b"})
    loop._cross_methods(store_conn, want="agent")
    rows = ms.judgeable(store_conn, limit=1000)
    ranked = rank.rank(rows, ceiling_gib=22.0, conn=store_conn)
    plan = {r["name"]: r for r in screen.plan(ranked, missing=lambda n: [n])}
    assert plan["plan-edit-test:q3-4b"]["state"] == screen.READY
    shared = nonmodel_share.reserve([r for r in rows if r["name"].endswith(":q3-4b")], 180 * 60.0, lambda row: 30.0)
    assert {kind for _, kind, _ in shared.reserved} == {"harness"}


# --- record(): what it passes on, pinned for the mutation gate --------------------------------------------------

SPEC = "q3-4b"


def _verdict(**kw):
    return adopt.Verdict(**{"lane": "agent", "incumbent": "q3-8b", "challenger": "q3-4b", "adopt": True,
                            "why": "w", "how": adopt.BY_HAND, **kw})


def test_a_recorded_candidate_carries_the_verdicts_lane():
    from harness import candidates
    conn = ms.connect()
    try:
        adopt.record(conn, _verdict(), spec=SPEC)
        assert candidates.get(conn, SPEC)["lane"] == "agent"
    finally:
        conn.close()


def test_a_verdict_naming_no_candidate_is_refused_with_why():
    conn = ms.connect()
    try:
        with pytest.raises(ValueError, match="is not a spec any runner takes, so an adoption of it could never be served"):
            adopt.record(conn, _verdict(challenger="", adopt=False), spec="")
    finally:
        conn.close()


def test_only_a_by_hand_adoption_is_fitted_to_the_machine(monkeypatch):
    fitted = []
    monkeypatch.setattr(adopt, "fit", lambda conn, cid, machine: fitted.append(cid) or (True, ""))
    conn = ms.connect()
    try:
        adopt.record(conn, _verdict(adopt=True, how=adopt.BY_HAND), spec=SPEC)
        assert len(fitted) == 1
        adopt.record(conn, _verdict(adopt=False, how=adopt.BY_HAND), spec=SPEC)
        assert len(fitted) == 1
    finally:
        conn.close()


def test_the_incumbent_is_looked_up_in_the_verdicts_lane(monkeypatch):
    asked = []
    monkeypatch.setattr(adopt, "_incumbent_id", lambda conn, lane, name: asked.append((lane, name)))
    conn = ms.connect()
    try:
        adopt.record(conn, _verdict(), spec=SPEC)
    finally:
        conn.close()
    assert asked == [("agent", "q3-8b")]


def test_a_reference_challenger_keeps_the_incumbent_through_the_guards(monkeypatch):
    seen = []
    real = adopt._control_guard
    monkeypatch.setattr(adopt, "_control_guard", lambda v, spec: seen.append(v) or real(v, spec))
    monkeypatch.setattr(adopt, "is_reference", lambda candidate: candidate == "q3-4b")
    conn = ms.connect()
    try:
        adopt.record(conn, _verdict(), spec=SPEC)
    finally:
        conn.close()
    assert [(v.incumbent, v.adopt) for v in seen] == [("q3-8b", False)]


def test_a_winning_harness_keeps_everything_but_its_win():
    v = adopt.Verdict("agent", "q3-4b", "plan-edit-test/q3-4b", True, "beats q3-4b", adopt.BY_HAND,
                      reasons.UNDERPOWERED, {"power": {"cases": 3}})
    got = adopt._harness_guard(v, "plan-edit-test:q3-4b")
    assert got == dataclasses.replace(v, adopt=False, why=got.why)
    assert got.why == ("a harness is a loop the lane runs, not a model the gateway serves; its win is recorded "
                       "and never a lane default (beats q3-4b)")
