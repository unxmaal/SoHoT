from __future__ import annotations

import pytest

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI

SCOPE = "a-guard-built-and-tested-that-nothing-invokes"
CHUNK = {"choices": [{"index": 0, "delta": {"content": "1"}}]}


def _fn(body):
    if body.get("stream"):
        return [CHUNK] * 200
    return {"choices": [{"message": {"content": "ok"}}]}


@pytest.mark.gauntlet(SCOPE, site="harness/serve_check.py:check_cancel")
def test_short_request_after_cancel_passes():
    with FakeOpenAI() as fake:
        fake.reply(_fn)
        fake.interval(0.05)
        check = sc.check_cancel(sc.Client(fake.url, "k"), "m")
    assert check.ok is True
    assert check.gating is True
    assert check.name == "cancel"
    assert check.detail == "answered after cancel"


def test_stuck_after_cancel_fails(monkeypatch):
    monkeypatch.setitem(sc.THRESHOLDS, "after_cancel_s", 0.5)
    with FakeOpenAI() as fake:
        fake.reply(_fn)
        fake.interval(0.05)
        fake.delay(lambda n, b: 1.0 if n == 2 else 0.0)
        check = sc.check_cancel(sc.Client(fake.url, "k"), "m")
    assert check.ok is False
    assert "after cancel" in check.detail


def test_reply_without_choices_fails():
    with FakeOpenAI() as fake:
        fake.reply(lambda b: [CHUNK] * 200 if b.get("stream") else {"error": "busy"})
        fake.interval(0.05)
        check = sc.check_cancel(sc.Client(fake.url, "k"), "m")
    assert check.ok is False
    assert "after cancel" in check.detail


def test_stream_is_closed_before_the_follow_up_request():
    state = {"closed": False, "closed_at_chat": None}

    def post(url, body, headers, stream, timeout):
        if not stream:
            state["closed_at_chat"] = state["closed"]
            return {"choices": [{"message": {"content": "ok"}}]}

        def gen():
            try:
                for _ in range(200):
                    yield CHUNK
            finally:
                state["closed"] = True

        keep.append(gen())
        return keep[-1]

    keep: list = []
    check = sc.check_cancel(sc.Client("http://x", "k", post=post), "m")
    assert check.ok is True
    assert state["closed_at_chat"] is True
