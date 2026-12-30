"""FakeOpenAI serves scripted replies, delays and model info on loopback."""
from __future__ import annotations

import time

import httpx

from tests.fake_openai import FakeOpenAI

CHAT = "/v1/chat/completions"


def test_json_reply_round_trip():
    with FakeOpenAI() as fake:
        fake.reply(lambda b: {"choices": [{"message": {"content": "hi"}}]})
        r = httpx.post(fake.url + CHAT, json={"model": "m"})
        assert r.json() == {"choices": [{"message": {"content": "hi"}}]}
        assert fake.requests[0]["body"]["model"] == "m"
        assert fake.requests[0]["path"] == CHAT


def test_sse_reply_streams_chunks():
    with FakeOpenAI() as fake:
        fake.reply(lambda b: [{"a": 1}, {"a": 2}])
        r = httpx.post(fake.url + CHAT, json={"model": "m", "stream": True})
        lines = [x for x in r.text.split("\n") if x]
        assert lines == ['data: {"a": 1}', 'data: {"a": 2}', "data: [DONE]"]


def test_delay_holds_first_byte():
    with FakeOpenAI() as fake:
        fake.reply(lambda b: {"ok": 1})
        fake.delay(0.3)
        t0 = time.monotonic()
        httpx.post(fake.url + CHAT, json={})
        assert time.monotonic() - t0 >= 0.3


def test_delay_fn_sees_the_request_number():
    with FakeOpenAI() as fake:
        fake.delay(lambda n, b: 0.0)
        fake.reply(lambda b: {"n": len(fake.requests)})
        a = httpx.post(fake.url + CHAT, json={}).json()
        b = httpx.post(fake.url + CHAT, json={}).json()
        assert (a, b) == ({"n": 1}, {"n": 2})


def test_info_serves_both_routes():
    with FakeOpenAI() as fake:
        d = {"data": [{"model_name": "x"}]}
        fake.info(d)
        assert httpx.get(fake.url + "/v1/models").json() == d
        assert httpx.get(fake.url + "/v1/model/info").json() == d


def test_headers_are_lower_case():
    with FakeOpenAI() as fake:
        fake.reply(lambda b: {})
        httpx.post(fake.url + CHAT, json={}, headers={"X-LiteLLM-Tags": "purpose:smoke"})
        assert fake.requests[0]["headers"]["x-litellm-tags"] == "purpose:smoke"
