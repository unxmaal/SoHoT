"""Harness and tool proposals reach the exam: intake, a submitted answer, gptme output, the seeds and a failed install (#2509)."""
from __future__ import annotations

import json

import pytest

from evals import core
from evals.runners import external
from evals.runners.base import RunnerError
from harness import harness_intake as intake
from harness import harnesses, methods, reasons, screen
from harness import memory_store as ms


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def propose(conn, name, category=ms.TOOL):
    ms.record(conn, ms.Seen(name=name, source="harness-search-coding-agent", url=f"https://github.com/{name.partition(':')[2]}",
                            why=name, lane="agent", category=category))


def cross(conn, spec):
    ms.record(conn, ms.Seen(name=spec, source=methods.CROSSING_SOURCE, kind=methods.CROSSING_KIND, lane="agent", resolved=spec, why=spec))


def state(conn, name):
    return conn.execute("SELECT state FROM proposals WHERE name = ?", (name,)).fetchone()["state"]


def trajectory(status, submission, last="The answer is **6020**."):
    return {"info": {"exit_status": status, "submission": submission},
            "messages": [{"role": "assistant", "content": "looking", "extra": {"actions": [{"command": "ls"}]}},
                         {"role": "tool", "extra": {"returncode": 0}},
                         {"role": "assistant", "content": last, "extra": {"actions": [{"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"}]}},
                         {"role": "exit", "content": "", "extra": {"exit_status": status, "submission": submission}}]}


# --- the answer a submit command leaves ----------------------------------------------------------------------------

def test_a_submit_that_prints_nothing_is_answered_by_the_message_that_ran_it():
    steps, final, stopped = external.parse_trajectory(trajectory("Submitted", ""), "mini-swe-agent")
    assert stopped == "answered" and "6020" in final and len(steps) == 2


def test_a_submission_the_harness_printed_is_the_answer_over_the_message():
    assert external.parse_trajectory(trajectory("Submitted", "4650"), "mini-swe-agent")[1] == "4650"


@pytest.mark.parametrize("status", ["LimitsExceeded", "TimeExceeded"])
def test_a_run_cut_at_a_cap_has_no_answer_to_borrow(status):
    assert external.parse_trajectory(trajectory(status, ""), "mini-swe-agent")[1] == ""


# --- gptme's output ------------------------------------------------------------------------------------------------

def msg(role, content, **meta):
    return json.dumps({"type": "message", "role": role, "content": content, "metadata": meta})


GPTME = "\n".join([
    "· Auto-generated conversation name: x",
    json.dumps({"type": "event", "role": "assistant", "content": "not a message"}),
    msg("user", "task"),
    msg("assistant", "I will look.", usage={"input_tokens": 50, "output_tokens": 7}),
    msg("system", "Ran command: ls\nfirst.py"),
    msg("assistant", "The answer is 6020.", usage={"input_tokens": 80, "output_tokens": 9}),
    msg("user", "<system>No tool call detected</system>", harness_nudge=True),
    "· WARNING  Autonomous mode: No tools used after 2 confirmations. Exiting.",
])


def test_gptme_output_is_steps_tokens_and_the_last_assistant_message():
    steps, final, stopped = external.parse_gptme(GPTME)
    assert final == "The answer is 6020." and stopped == "answered"
    assert [(s.get("prompt_tokens"), s.get("completion_tokens"), len(s["calls"])) for s in steps] == [(50, 7, 1), (80, 9, 0)]


def test_gptme_output_with_no_assistant_message_is_not_a_run():
    with pytest.raises(ValueError):
        external.parse_gptme("· WARNING nothing\n" + msg("user", "task"))


def test_a_run_reads_the_file_its_format_is_written_to(tmp_path):
    (tmp_path / "harness.log").write_text(GPTME, encoding="utf-8")
    (tmp_path / "trajectory.json").write_text(json.dumps(trajectory("Submitted", "")), encoding="utf-8")
    assert external.read_run("gptme-json", tmp_path)[1] == "The answer is 6020."
    assert "6020" in external.read_run("mini-swe-agent", tmp_path)[1]


# --- the seeds -----------------------------------------------------------------------------------------------------

def test_the_seeds_are_declared_pinned_and_cross_the_incumbent_as_non_model_rows():
    by = {d.name: d for d in harnesses.load()}
    assert {"gptme", "verify-first"} <= set(by)
    g = by["gptme"]
    assert (g.runner, g.pin, g.lanes, g.cross, g.control) == ("external", "0.39.0", ("agent",), True, False)
    assert g.external["format"] == "gptme-json" and g.external["resolved_by"] == "2026-12-19"
    v = by["verify-first"]
    assert (v.runner, v.source, v.cross) == ("workflow", harnesses.IN_REPO, True)
    for spec in ("gptme:llamacpp:m", "verify-first:llamacpp:m"):
        assert methods.runs_in(spec, "agent") and not methods.runs_in(spec, "repo") and not methods.is_control(spec)


def test_a_gptme_command_line_reaches_only_the_lane_gateway_and_its_own_dirs():
    g = {d.name: d for d in harnesses.load()}["gptme"]
    env = g.external["env"]
    assert env["OPENAI_BASE_URL"] == "{api_base}" and env["XDG_DATA_HOME"].startswith("{work}/")
    assert "-n" in g.external["argv"] and g.external["argv"][-1] == "{task}"


# --- a repo a declaration installs ---------------------------------------------------------------------------------

def test_a_proposed_repo_a_declaration_installs_is_linked_to_the_rows_that_measure_it(conn):
    cross(conn, "mini-swe-agent:llamacpp:m")
    cross(conn, "gptme:llamacpp:m")
    propose(conn, "harness:swe-agent/mini-swe-agent")
    propose(conn, "tool:gptme/gptme")
    got = {r.name: r for r in intake.intake(conn)}
    assert got["harness:swe-agent/mini-swe-agent"].crossings == ["mini-swe-agent:llamacpp:m"]
    assert got["tool:gptme/gptme"].declared == "gptme" and got["tool:gptme/gptme"].crossings == ["gptme:llamacpp:m"]
    assert state(conn, "harness:swe-agent/mini-swe-agent") == state(conn, "tool:gptme/gptme") == "ignored"
    edge = conn.execute("SELECT COUNT(*) AS n FROM edges e JOIN proposals s ON s.id = e.src WHERE s.name = ? AND e.relation = ?",
                        ("tool:gptme/gptme", intake.LINK)).fetchone()["n"]
    assert edge == 1


def test_the_repo_is_matched_without_regard_to_case_and_a_second_pass_changes_nothing(conn):
    propose(conn, "harness:GPTme/GPTme")
    assert [r.declared for r in intake.intake(conn)] == ["gptme"]
    assert intake.intake(conn) == []


def test_a_repo_nothing_declares_waits_for_a_declaration_and_is_reported_not_answered(conn):
    propose(conn, "harness:aider-ai/aider")
    rows = intake.intake(conn)
    assert [(r.name, r.declared) for r in rows] == [("harness:aider-ai/aider", "")]
    assert state(conn, "harness:aider-ai/aider") == ""
    text = "\n".join(intake.lines(rows))
    assert "1 awaiting a declaration" in text and "harness:aider-ai/aider" in text


def test_only_harness_and_tool_proposals_of_the_tool_category_are_read(conn):
    propose(conn, "workflow:claude-code@1:x")
    propose(conn, "harness:gptme/gptme", category=ms.TECHNIQUE)
    propose(conn, "harness:no-slash")
    assert intake.intake(conn) == []


def test_a_declaration_with_no_repo_source_matches_nothing():
    only = [d for d in harnesses.load() if d.source == harnesses.IN_REPO]
    assert intake.declared_sources(only) == {}


# --- a harness that cannot be installed ----------------------------------------------------------------------------

def test_an_install_that_fails_is_a_queued_harness_defect_with_its_reason_not_a_decline(tmp_path, monkeypatch):
    d = {x.name: x for x in harnesses.load()}["gptme"]
    monkeypatch.setattr("harness.runtime_trials.can_sandbox", lambda: True)

    def refused(argv, cwd=None, **kw):
        class Done:
            returncode, stdout, stderr = 1, "", "no network to the index"
        return Done()

    monkeypatch.setattr("harness.runtime_trials._sandbox_run", lambda argv, root, net, timeout, run: (1, "no network to the index"))
    with pytest.raises(RunnerError) as exc:
        external.install(d, tmp_path, refused)
    assert exc.value.failure_class == reasons.HARNESS_ERROR
    summary = {"gptme/m": {"passed": 0, "failure_classes": {reasons.HARNESS_ERROR: 5}, "failures": [str(exc.value)]}}
    got = screen.outcome(0, summary, candidate="gptme/m", key="gptme/m")
    assert (got.outcome, got.reason, got.failure_class) == ("queued", reasons.HARNESS, reasons.HARNESS_ERROR)
    assert "no network to the index" in got.detail and "gptme" in got.detail


def test_the_cost_metrics_a_harness_row_carries_have_a_direction():
    for name in harnesses.Cost().metrics():
        assert core.METRIC_DIRECTION[name] == "lower"


def test_the_queue_report_runs_intake_and_prints_its_section(conn, capsys):
    import argparse
    from harness.commands import loop
    propose(conn, "harness:aider-ai/aider")
    conn.commit()
    assert loop._report(argparse.Namespace(lane="", run=False), []) == 0
    assert "=== harness intake ===" in capsys.readouterr().out
