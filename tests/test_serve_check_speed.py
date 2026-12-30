from __future__ import annotations

import re

import pytest

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI

SCOPE = "a-guard-built-and-tested-that-nothing-invokes"
CONTENT = {"choices": [{"index": 0, "delta": {"content": "x"}, "finish_reason": None}]}
LAST = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
USAGE = {"prompt_tokens": 1000, "completion_tokens": 100}


def _check(chunks):
    with FakeOpenAI() as fake:
        fake.reply(lambda b: chunks)
        fake.delay(0.5)
        fake.interval(1.0)
        check = sc.check_speed(sc.Client(fake.url, "k"), "m")
        return check, fake.requests


@pytest.mark.gauntlet(SCOPE, site="harness/serve_check.py:check_speed")
def test_speed_from_usage_and_time():
    check, _ = _check([CONTENT, {**LAST, "usage": USAGE}])
    m = re.fullmatch(r"prefill (\d+) tok/s, decode (\d+) tok/s", check.detail)
    assert m, check.detail
    assert 1500 <= int(m.group(1)) <= 2000
    assert 80 <= int(m.group(2)) <= 100
    assert check.gating is False
    assert check.ok is True
    assert check.name == "speed"


def test_no_usage_is_not_ok():
    check, _ = _check([CONTENT, LAST])
    assert check.ok is False
    assert check.detail == "no usage"
    assert check.gating is False


def test_request_asks_for_usage_in_a_stream():
    _, requests = _check([CONTENT, {**LAST, "usage": USAGE}])
    body = requests[0]["body"]
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert body["max_tokens"] == 128


def test_prefill_waits_for_the_first_content_chunk():
    role = {"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}
    check, _ = _check([role, CONTENT, {**LAST, "usage": USAGE}])
    m = re.fullmatch(r"prefill (\d+) tok/s, decode (\d+) tok/s", check.detail)
    assert m, check.detail
    assert 500 <= int(m.group(1)) <= 800


def test_usage_comes_from_the_last_chunk_that_has_it():
    early = {**CONTENT, "usage": {"prompt_tokens": 10, "completion_tokens": 10}}
    check, _ = _check([early, {**LAST, "usage": USAGE}])
    m = re.fullmatch(r"prefill (\d+) tok/s, decode (\d+) tok/s", check.detail)
    assert m, check.detail
    assert 1500 <= int(m.group(1)) <= 2000
