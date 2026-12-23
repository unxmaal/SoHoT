"""Loop-level candidates: declaration, cost, and the current harness against itself. #2509."""
from __future__ import annotations

import dataclasses
import threading

import pytest

from evals import run
from evals.core import Result, load_cases
from evals.runners.agent import AgentRunner
from evals.runners.base import BaseRunner
from evals.runners.harness import HarnessRunner
from harness import harnesses, methods, paired
from tests.test_agent_lane import CASES, Fake, case

PASS = [{"calls": [("list_dir", {})]}, {"calls": [("read_file", {"path": "config/production.ini"})]},
        {"content": "Production listens on 8443."}]
GOOD = {"name": "x", "source": "https://example.org/x", "pin": "v1.2.3", "runner": "identity"}


def exam(wrap, count=7):
    """Rows for the first `count` agent cases against a scripted gateway; only read-service-port is answered."""
    cases = [case("agent-read-service-port")] + [c for c in load_cases(CASES) if c.id != "agent-read-service-port"][:count - 1]
    rows, servers = [], []
    try:
        for c in cases:
            s = Fake(PASS if c.id == "agent-read-service-port" else [])
            threading.Thread(target=s.serve_forever, daemon=True).start()
            servers.append(s)
            rows.append(dataclasses.asdict(wrap(AgentRunner(s.url, "fake")).run(c)))
    finally:
        for s in servers:
            s.shutdown()
    return rows


def current(base):
    return HarnessRunner(base, harnesses.of("current:fake"), harnesses.IMPLEMENTATIONS["identity"]())


class Planted(harnesses.Implementation):
    def execute(self, case, lane_runner, run_dir):
        row = lane_runner.run(case)
        row.passed, row.failure_class = True, ""
        return harnesses.Outcome(row, harnesses.Cost())


def test_current_harness_against_itself_is_identical():
    bare, wrapped = exam(lambda r: r), exam(current)
    assert [r["passed"] for r in bare] == [True] + [False] * 6
    cell = paired.pair(bare, wrapped)
    assert cell.verdict == "identical" and cell.discordant == 0 and cell.unchanged == 7


def test_a_planted_harness_that_changes_outcomes_differs():
    wrapped = exam(lambda b: HarnessRunner(b, harnesses.of("current:fake"), Planted()))
    cell = paired.pair(exam(lambda r: r), wrapped)
    assert cell.verdict == "differs" and cell.ahead and cell.gained == 6


class Stub(BaseRunner):
    candidate = "stub"

    def __init__(self, cloud):
        self.cloud = cloud

    def run(self, c):
        return Result(c.id, "stub", True, 0.1, 0, "", metrics={"prompt_tokens": 100, "completion_tokens": 20,
                                                              "agent_tool_calls": 3})


@pytest.mark.parametrize("cloud, local, remote", [(False, 120, 0), (True, 0, 120)])
def test_cost_is_local_tokens_cloud_tokens_wall_and_tool_calls(cloud, local, remote):
    row = current(Stub(cloud)).run(case("agent-read-service-port"))
    m = row.metrics
    assert (m["harness_local_tokens"], m["harness_cloud_tokens"], m["harness_tool_calls"]) == (local, remote, 3)
    assert m["harness_wall_s"] >= 0 and row.candidate == "current/stub"


def test_a_cloud_lane_runner_is_cloud():
    from evals.runners.claude_agent import ClaudeAgentRunner
    assert ClaudeAgentRunner("opus").cloud and not AgentRunner("http://127.0.0.1:9", "fake").cloud


@pytest.mark.parametrize("change", [{"pin": "latest"}, {"pin": ""}, {"pin": "HEAD"}, {"source": ""},
                                    {"source": "http://example.org/x"}, {"runner": "ghost"},
                                    {"lanes": ["code"]}, {"name": "Bad Name"}])
def test_a_harness_without_a_fixed_pin_is_refused(change):
    with pytest.raises(ValueError):
        harnesses.from_row({**GOOD, **change})
    assert harnesses.from_row(GOOD).pin == "v1.2.3"


def test_the_declared_harnesses_are_registered_as_methods():
    assert [d.name for d in harnesses.load()] == ["current", "mini-swe-agent", "plan-edit-test", "gptme", "verify-first"]
    got = methods.parse("current:fake")
    assert got.base == "fake" and methods.is_control("current:fake")
    assert methods.crossings("agent", lambda lane: "fake") == [
        "current:fake", "mini-swe-agent:fake", "plan-edit-test:fake", "gptme:fake", "verify-first:fake"]
    assert methods.crossings("repo", lambda lane: "fake") == ["current:fake"]


def test_a_harness_spec_runs_only_agent_and_repo_cases():
    assert methods.runs_in("current:fake", "agent") and methods.runs_in("current:fake", "repo")
    assert not methods.runs_in("current:fake", "code")
    cases = load_cases(CASES) + load_cases(CASES.parent / "code")
    assert {c.modality for c in run.cases_for("current:fake", cases)} == {"agent"}


def test_build_runner_wraps_the_lanes_own_runner_for_the_base():
    r = run.build_runner("current:fake", "http://127.0.0.1:9", None, modality="agent")
    assert isinstance(r, HarnessRunner) and isinstance(r.base, AgentRunner) and r.candidate == "current/fake"
    run.set_budget(r, 777)
    assert r.base.max_tokens == 777
