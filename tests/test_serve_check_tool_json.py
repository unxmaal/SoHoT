from __future__ import annotations

import json

import pytest

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI


def _reply(args: str) -> dict:
    return {"choices": [{"index": 0, "message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": args}}]},
        "finish_reason": "tool_calls"}]}


GOOD = _reply(json.dumps({"city": "Paris"}))


@pytest.mark.gauntlet("a-guard-built-and-tested-that-nothing-invokes", site="harness/serve_check.py:check_tool_json")
def test_all_tries_parse_passes():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: GOOD)
        out = sc.check_tool_json(sc.Client(fake.url, "k"), "m")
    assert out.ok is True
    assert out.detail == "20/20"


def test_one_bad_try_fails():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: _reply('{"city": "Paris"') if len(fake.requests) == 7 else GOOD)
        out = sc.check_tool_json(sc.Client(fake.url, "k"), "m")
        sent = len(fake.requests)
    assert out.ok is False
    assert out.detail == "19/20"
    assert sent == 20


def test_tries_argument_is_honoured():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: GOOD)
        sc.check_tool_json(sc.Client(fake.url, "k"), "m", tries=3)
        sent = len(fake.requests)
    assert sent == 3


def test_args_must_be_an_object():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: _reply('["Paris"]') if len(fake.requests) == 7 else GOOD)
        out = sc.check_tool_json(sc.Client(fake.url, "k"), "m")
    assert out.ok is False
    assert "19/20" in out.detail
