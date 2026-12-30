from __future__ import annotations

import pytest

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI

SCOPE = "a-guard-built-and-tested-that-nothing-invokes"


def _calls(*cities):
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"c{i}", "type": "function", "function": {"name": "get_weather", "arguments": f"{{\"city\":\"{city}\"}}"}}
        for i, city in enumerate(cities)]}, "finish_reason": "tool_calls"}]}


@pytest.mark.gauntlet(SCOPE, site="harness/serve_check.py:check_parallel_tools")
def test_two_calls_ok():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: _calls("Paris", "Tokyo"))
        check = sc.check_parallel_tools(sc.Client(fake.url, "k"), "m")
    assert check.ok is True
    assert check.gating is False
    assert check.name == "parallel_tools"
    assert check.detail == "2 tool calls"


def test_one_call_not_ok_but_not_gating():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: _calls("Paris"))
        check = sc.check_parallel_tools(sc.Client(fake.url, "k"), "m")
    assert check.ok is False
    assert check.gating is False
    assert sc.verdict([check]) is True


def test_same_city_twice_not_ok():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: _calls("Paris", "Paris"))
        check = sc.check_parallel_tools(sc.Client(fake.url, "k"), "m")
    assert check.ok is False


def test_call_without_city_is_not_distinct():
    no_city = {"id": "c0", "type": "function", "function": {"name": "get_weather", "arguments": "{}"}}
    paris = {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": "{\"city\":\"Paris\"}"}}
    reply = {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [no_city, paris]}, "finish_reason": "tool_calls"}]}
    with FakeOpenAI() as fake:
        fake.reply(lambda body: reply)
        check = sc.check_parallel_tools(sc.Client(fake.url, "k"), "m")
    assert check.ok is False
