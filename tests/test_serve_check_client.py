from __future__ import annotations

import pytest

from harness import serve_check as sc
from tests.fake_openai import FakeOpenAI


def test_chat_posts_to_v1_with_key_and_tag():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: {"echo": 1})
        out = sc.Client(fake.url, "k").chat({"model": "m"}, 5)
        req = fake.requests[0]
    assert out == {"echo": 1}
    assert req["path"] == "/v1/chat/completions"
    assert req["headers"]["authorization"] == "Bearer k"
    assert req["headers"]["x-litellm-tags"] == "purpose:smoke"
    assert req["body"]["stream"] is False


def test_stream_yields_parsed_chunks():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: [{"a": 1}, {"a": 2}])
        got = list(sc.Client(fake.url, "k").stream({"model": "m"}, 5))
        body = fake.requests[0]["body"]
    assert got == [{"a": 1}, {"a": 2}]
    assert body["stream"] is True


def test_ttft_counts_to_the_first_delta():
    with FakeOpenAI() as fake:
        fake.delay(0.3)
        fake.reply(lambda body: [{"choices": [{"index": 0, "delta": {"content": "x"}}]}])
        assert sc.Client(fake.url, "k").ttft({"model": "m"}, 5) >= 0.3


def test_ttft_without_delta_raises():
    with FakeOpenAI() as fake:
        fake.reply(lambda body: [{"choices": [{"index": 0, "delta": {}}]}])
        with pytest.raises(ValueError):
            sc.Client(fake.url, "k").ttft({"model": "m"}, 5)


def test_post_is_injectable():
    calls = []

    def f(url, body, headers, stream, timeout):
        calls.append(dict(url=url, body=body, headers=headers, stream=stream, timeout=timeout))
        return {"ok": 1}

    out = sc.Client("http://x", "k", post=f).chat({}, 5)
    assert out == {"ok": 1}
    assert len(calls) == 1
    assert calls[0]["url"] == "http://x/v1/chat/completions"
    assert calls[0]["stream"] is False


def test_run_turns_an_error_into_a_failed_check():
    c = sc._run("x", True, lambda: 1 / 0)
    assert c.ok is False
    assert c.gating is True
    assert c.detail.startswith("error: ZeroDivisionError")
