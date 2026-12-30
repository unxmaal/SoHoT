from __future__ import annotations

from pathlib import Path

from harness import battery
from harness.battery import PiRun

FIXTURE = (Path(__file__).parent / "fixtures" / "pi_stream_ok.jsonl").read_text(encoding="utf-8").splitlines()


def test_ok_stream():
    assert battery.parse_pi_stream(FIXTURE) == PiRun(
        settled=True, aborted=False, tokens_in=1200, tokens_out=300, tools=["bash", "edit"], error=""
    )


def test_no_settled_line():
    pi = battery.parse_pi_stream(FIXTURE[:-1])
    assert pi.settled is False
    assert pi.error == "no agent_settled"


def test_bad_lines_skipped():
    lines = FIXTURE[:3] + ["not json", "[1]"] + FIXTURE[3:]
    assert battery.parse_pi_stream(lines) == battery.parse_pi_stream(FIXTURE)


def test_aborted_and_tool_order_kept():
    lines = [l.replace('"aborted":false', '"aborted":true') for l in FIXTURE]
    lines.insert(4, '{"type":"tool_execution_start","toolCallId":"c3","toolName":"bash","args":{"command":"pwd"}}')
    pi = battery.parse_pi_stream(lines)
    assert pi.aborted is True
    assert pi.tools == ["bash", "edit", "bash"]
