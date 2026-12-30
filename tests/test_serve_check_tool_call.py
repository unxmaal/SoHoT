from __future__ import annotations

import pytest

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI

SCOPE = "a-guard-built-and-tested-that-nothing-invokes"

GOOD = {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
    {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": "{\"city\":\"Paris\"}"}}]},
    "finish_reason": "tool_calls"}]}


@pytest.mark.gauntlet(SCOPE, site="harness/serve_check.py:check_tool_call")
def test_tool_call_passes_on_a_good_reply():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: GOOD)
        check = sc.check_tool_call(sc.Client(fake.url, "k"), "m")
    assert check.ok is True
    assert check.gating is True
    assert check.name == "tool_call"


def test_tool_call_fails_on_plain_text():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: {"choices": [{"message": {"role": "assistant", "content": "It is sunny."}}]})
        check = sc.check_tool_call(sc.Client(fake.url, "k"), "m")
    assert check.ok is False
    assert "no tool call" in check.detail


def test_tool_call_sends_the_smoke_tag():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: GOOD)
        sc.check_tool_call(sc.Client(fake.url, "k"), "m")
        req = fake.requests[0]
    assert req["headers"]["x-litellm-tags"] == "purpose:smoke"
    assert req["body"]["tools"] == sc.TOOLS


def test_tool_call_error_is_a_failed_check():
    with FakeOpenAI() as fake:
        check = sc.check_tool_call(sc.Client(fake.url, "k"), "m")
    assert check.ok is False
    assert check.detail.startswith("error:")
