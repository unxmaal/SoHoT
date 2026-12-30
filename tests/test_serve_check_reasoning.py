from __future__ import annotations

import pytest

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI

SCOPE = "a-guard-built-and-tested-that-nothing-invokes"


@pytest.mark.gauntlet(SCOPE, site="harness/serve_check.py:check_reasoning_split")
def test_think_tags_in_content_fail():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: {"choices": [{"message": {"role": "assistant", "content": "<think>hmm</think>4"}}]})
        check = sc.check_reasoning_split(sc.Client(fake.url, "k"), "m")
    assert check.ok is False
    assert "<think>" in check.detail


def test_reasoning_content_field_passes():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: {"choices": [{"message": {"role": "assistant", "content": "4", "reasoning_content": "hmm"}}]})
        check = sc.check_reasoning_split(sc.Client(fake.url, "k"), "m")
    assert check.ok is True
    assert check.detail == "reasoning_content separate"


def test_plain_answer_passes():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: {"choices": [{"message": {"role": "assistant", "content": "4"}}]})
        check = sc.check_reasoning_split(sc.Client(fake.url, "k"), "m")
    assert check.ok is True
    assert check.name == "reasoning_split"
    assert check.gating is True
