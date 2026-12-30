from __future__ import annotations

import pytest

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI

SCOPE = "a-guard-built-and-tested-that-nothing-invokes"


def _chunk(delta, finish=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _frag(args):
    return _chunk({"tool_calls": [{"index": 0, "function": {"arguments": args}}]})


def _call_chunks(last_finish):
    return [
        _chunk({"tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                "function": {"name": "get_weather", "arguments": ""}}]}),
        _frag("{\"ci"), _frag("ty\":\"Pa"), _frag("ris\"}"),
        _chunk({}, last_finish),
    ]


def _run(chunks):
    with FakeOpenAI() as fake:
        fake.reply(lambda body: chunks)
        return sc.check_stream_tool(sc.Client(fake.url, "k"), "m")


@pytest.mark.gauntlet(SCOPE, site="harness/serve_check.py:check_stream_tool")
def test_split_arguments_fold():
    check = _run(_call_chunks("tool_calls"))
    assert check.ok is True
    assert check.gating is True
    assert check.name == "stream_tool"
    assert check.detail == "get_weather {\"city\":\"Paris\"}"


def test_finish_reason_must_be_tool_calls():
    check = _run(_call_chunks("stop"))
    assert check.ok is False
    assert "finish_reason" in check.detail


def test_no_tool_delta_fails():
    check = _run([_chunk({"content": "sunny"}), _chunk({}, "stop")])
    assert check.ok is False
    assert "no tool call delta" in check.detail


def test_fragments_fold_by_index():
    def frag(i, args):
        return _chunk({"tool_calls": [{"index": i, "function": {"arguments": args}}]})
    chunks = [
        _chunk({"tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                "function": {"name": "get_weather", "arguments": ""}}]}),
        _chunk({"tool_calls": [{"index": 1, "id": "c2", "type": "function",
                                "function": {"name": "get_weather", "arguments": ""}}]}),
        frag(0, "{\"city\":"), frag(1, "{\"city\":"), frag(0, "\"Paris\"}"), frag(1, "\"Tokyo\"}"),
        _chunk({}, "tool_calls"),
    ]
    check = _run(chunks)
    assert check.ok is True
    assert check.detail == "get_weather {\"city\":\"Paris\"}"
