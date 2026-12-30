from __future__ import annotations

import re

import pytest

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI

SCOPE = "a-guard-built-and-tested-that-nothing-invokes"
CHUNK = [{"choices": [{"index": 0, "delta": {"content": "9"}}]}]


def _run(delay):
    with FakeOpenAI() as fake:
        fake.reply(lambda body: CHUNK)
        fake.delay(delay)
        check = sc.check_cache(sc.Client(fake.url, "k"), "m")
    return check, fake.requests


@pytest.mark.gauntlet(SCOPE, site="harness/serve_check.py:check_cache")
def test_fast_second_turn_passes():
    check, _ = _run(lambda n, b: 1.0 if n == 1 else 0.2)
    assert check.ok is True
    assert check.name == "cache"
    assert check.gating is True
    assert "turn two" in check.detail


def test_slow_second_turn_fails():
    check, _ = _run(1.0)
    assert check.ok is False
    assert "turn two" in check.detail


def test_second_turn_extends_the_first():
    _, requests = _run(0.0)
    first, second = requests[0]["body"], requests[1]["body"]
    assert second["messages"][:1] == first["messages"]
    assert second["messages"][-1]["role"] == "user"


def test_turns_have_the_specified_shape():
    _, requests = _run(0.0)
    first, second = requests[0]["body"], requests[1]["body"]
    content = first["messages"][0]["content"]
    assert len(first["messages"]) == 1
    assert 60000 <= len(content) <= 60100
    assert content.startswith("line 1: ")
    assert content.endswith("\nHow many lines are above? Answer with a number.")
    assert second["messages"][1:] == [
        {"role": "assistant", "content": "Noted."},
        {"role": "user", "content": "What is the first line? Reply with it only."},
    ]
    assert first["max_tokens"] == second["max_tokens"] == 16


def test_detail_names_each_turn_in_order():
    check, _ = _run(lambda n, b: 1.0 if n == 1 else 0.1)
    one, two = (float(x) for x in re.findall(r"(\d+\.\d+)s", check.detail))
    assert one >= 1.0 > two


def test_ratio_is_read_at_call_time(monkeypatch):
    monkeypatch.setitem(sc.THRESHOLDS, "cache_ratio", 0.01)
    check, _ = _run(lambda n, b: 1.0 if n == 1 else 0.3)
    assert check.ok is False


def test_each_request_is_bounded_by_request_s():
    seen = []

    def post(url, body, headers, stream, timeout):
        seen.append(timeout)
        return iter(CHUNK)

    sc.check_cache(sc.Client("http://x", "k", post=post), "m")
    assert seen == [sc.REQUEST_S, sc.REQUEST_S]
