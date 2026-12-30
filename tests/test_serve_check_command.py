from __future__ import annotations

import json

import pytest

from harness import cli, paths
from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI

SCOPE = "a-guard-built-and-tested-that-nothing-invokes"
NAMES = ["tool_call", "tool_json", "stream_tool", "parallel_tools", "reasoning_split", "needle", "cache", "cancel", "speed"]


def _content(text):
    return {"choices": [{"index": 0, "delta": {"content": text}}]}


def _bad(body):
    return [_content("x")] if body.get("stream") else {"choices": [{"message": {"content": "x"}}]}


def _call(i, city):
    return {"index": i, "id": f"c{i}", "type": "function", "function": {"name": "get_weather", "arguments": json.dumps({"city": city})}}


def _good(body):
    tools, stream = body.get("tools"), body.get("stream")
    if tools and stream:
        frag = {"index": 0, "id": "c0", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Paris"}'}}
        return [{"choices": [{"index": 0, "delta": {"tool_calls": [frag]}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}]
    if tools and body.get("parallel_tool_calls"):
        return {"choices": [{"message": {"content": None, "tool_calls": [_call(0, "Paris"), _call(1, "Tokyo")]}}]}
    if tools:
        return {"choices": [{"message": {"content": None, "tool_calls": [_call(0, "Paris")]}}]}
    text = body["messages"][-1]["content"]
    if "secret code" in text:
        return {"choices": [{"message": {"content": "ZEBRA-4417"}}]}
    if stream and "How many lines" in text:
        return [_content("x")]
    if stream:
        return [_content("a"), _content("b"), _content("c"), {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 3}}]
    return {"choices": [{"message": {"content": "4"}}]}


def _slow_first(n, b):
    first = b.get("stream") and len(b["messages"]) == 1 and "How many lines" in b["messages"][0]["content"]
    return 1.0 if first else 0.0


def _results():
    return sorted((paths.home() / "out" / "serve-check").glob("ornith-35b-*.json"))


@pytest.mark.gauntlet(SCOPE, site="harness/serve_check.py:run_all")
def test_run_all_runs_every_check_once():
    with FakeOpenAI() as fake:
        fake.reply(_bad)
        checks = sc.run_all(sc.Client(fake.url, "k"), "m", 1000)
    assert [c.name for c in checks] == NAMES


def test_command_exits_1_on_a_gating_failure():
    with FakeOpenAI() as fake:
        fake.reply(_bad)
        rc = cli.main(["serve-check", "ornith-35b", "--base", fake.url, "--ctx", "1000"])
    assert rc == 1
    files = _results()
    assert len(files) == 1
    assert json.loads(files[0].read_text(encoding="utf-8"))["verdict"] is False


def test_command_exits_0_when_all_gating_pass():
    with FakeOpenAI() as fake:
        fake.reply(_good)
        fake.delay(_slow_first)
        rc = cli.main(["serve-check", "ornith-35b", "--base", fake.url, "--ctx", "1000"])
    assert rc == 0
    data = json.loads(_results()[0].read_text(encoding="utf-8"))
    assert data["verdict"] is True
    assert data["ctx"] == 1000
    assert [c["name"] for c in data["checks"]] == NAMES


def test_unknown_model_without_ctx_exits_2():
    with FakeOpenAI() as fake:
        assert cli.main(["serve-check", "nope", "--base", fake.url]) == 2


def test_lines_say_ok_fail_or_note(monkeypatch, capsys):
    fixed = [sc.Check("a", True, True, "fine", 0.0), sc.Check("b", False, True, "broke", 0.0),
             sc.Check("c", False, False, "slow", 0.0)]
    monkeypatch.setattr(sc, "run_all", lambda c, m, ctx: fixed)
    rc = cli.main(["serve-check", "ornith-35b", "--base", "http://127.0.0.1:9", "--ctx", "1000"])
    out = capsys.readouterr().out.splitlines()
    assert rc == 1
    assert "ok a: fine" in out and "FAIL b: broke" in out and "note c: slow" in out
