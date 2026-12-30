from __future__ import annotations

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI

CHUNK = [{"choices": [{"index": 0, "delta": {"content": "9"}}]}]


def _run(delay):
    with FakeOpenAI() as fake:
        fake.reply(lambda body: CHUNK)
        fake.delay(delay)
        check = sc.check_cache(sc.Client(fake.url, "k"), "m")
    return check, fake.requests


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
