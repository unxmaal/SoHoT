from __future__ import annotations

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI

NEEDLE = "the secret code is ZEBRA-4417"
QUESTION = "What is the secret code? Reply with the code only."


def _reply(content):
    return lambda body: {"choices": [{"message": {"role": "assistant", "content": content}}]}


def _sent(ctx=10000, content="ZEBRA-4417"):
    with FakeOpenAI() as fake:
        fake.reply(_reply(content))
        check = sc.check_needle(sc.Client(fake.url, "k"), "m", ctx)
    return check, fake.requests[0]["body"]["messages"][-1]["content"]


def test_prompt_has_the_needle_at_30_percent():
    _, msg = _sent()
    assert 0.8 * 10000 * 3 * 0.95 <= len(msg) <= 0.8 * 10000 * 3 * 1.05
    assert 0.25 <= msg.index(NEEDLE) / len(msg) <= 0.35
    assert msg.endswith(QUESTION)


def test_found_passes():
    check, _ = _sent(content="ZEBRA-4417")
    assert check.ok is True
    assert check.name == "needle"
    assert check.gating is True


def test_missing_fails():
    check, _ = _sent(content="I don't know")
    assert check.ok is False
    assert "ctx 10000" in check.detail


def test_fill_is_read_at_call_time(monkeypatch):
    monkeypatch.setitem(sc.THRESHOLDS, "needle_fill", 0.4)
    _, msg = _sent()
    assert 0.4 * 10000 * 3 * 0.95 <= len(msg) <= 0.4 * 10000 * 3 * 1.05
