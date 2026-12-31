"""serving contract checks for agent models (#soh-os1.23)."""
from __future__ import annotations

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass

import httpx

from harness import purpose

NEEDLE_S = 600.0

REQUEST_S = 120.0

THRESHOLDS = {"json_tries": 20, "needle_fill": 0.8, "cache_ratio": 0.5, "after_cancel_s": 30.0}

TOOLS: list[dict] = [{"type": "function", "function": {"name": "get_weather", "description": "Get the current weather for a city.", "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]


@dataclass
class Check:
    name: str
    ok: bool
    gating: bool
    detail: str
    seconds: float


class Client:
    def __init__(self, base: str, key: str, post=None):
        self.base = base.rstrip("/")
        self.key = key
        self.post = post or _post

    def _call(self, body: dict, stream: bool, timeout: float):
        headers = {**({"Authorization": f"Bearer {self.key}"} if self.key else {}),
                   purpose.HEADER: purpose.TAG_PREFIX + purpose.SMOKE, "Content-Type": "application/json"}
        return self.post(url=f"{self.base}/v1/chat/completions", body={**body, "stream": stream},
                         headers=headers, stream=stream, timeout=timeout)

    def chat(self, body: dict, timeout: float) -> dict:
        return self._call(body, False, timeout)

    def stream(self, body: dict, timeout: float) -> Iterator[dict]:
        yield from self._call(body, True, timeout)

    def ttft(self, body: dict, timeout: float) -> float:
        start = time.monotonic()
        gen = self.stream(body, timeout)
        try:
            for chunk in gen:
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content") or delta.get("tool_calls"):
                        return time.monotonic() - start
        finally:
            gen.close()
        raise ValueError("no chunk with content or tool_calls")


def _stream_lines(url, body, headers, timeout):
    with httpx.stream("POST", url, json=body, headers=headers, timeout=timeout) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line.startswith("data: "):
                continue
            data = line[len("data: "):]
            if data.strip() == "[DONE]":
                return
            yield json.loads(data)


def _post(url, body, headers, stream, timeout):
    if stream:
        return _stream_lines(url, body, headers, timeout)
    r = httpx.post(url, json=body, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _run(name: str, gating: bool, fn) -> Check:
    start = time.monotonic()
    try:
        ok, detail = fn()
    except Exception as e:
        ok, detail = False, f"error: {type(e).__name__}: {e}"
    return Check(name, bool(ok), gating, detail, time.monotonic() - start)


def run_all(c, model, ctx) -> list[Check]:
    return [check_tool_call(c, model), check_tool_json(c, model), check_stream_tool(c, model),
            check_parallel_tools(c, model), check_reasoning_split(c, model), check_needle(c, model, ctx),
            check_cache(c, model), check_cancel(c, model), check_speed(c, model)]


def _tool_args_ok(reply: dict) -> bool:
    try:
        calls = reply["choices"][0]["message"].get("tool_calls") or []
        args = json.loads(calls[0]["function"]["arguments"])
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return False
    return isinstance(args, dict)


def check_tool_json(c, model, tries=THRESHOLDS["json_tries"]) -> Check:
    body = {"model": model, "messages": [{"role": "user", "content": "What is the weather in Paris? Use the get_weather tool."}],
            "tools": TOOLS, "tool_choice": "auto", "max_tokens": 256}

    def run():
        good = sum(_tool_args_ok(c.chat(body, REQUEST_S)) for _ in range(tries))
        return good == tries, f"{good}/{tries}"

    return _run("tool_json", True, run)


def verdict(checks) -> bool:
    return all(c.ok for c in checks if c.gating)


def check_tool_call(c, model) -> Check:
    body = {"model": model, "messages": [{"role": "user", "content": "What is the weather in Paris? Use the get_weather tool."}],
            "tools": TOOLS, "tool_choice": "auto", "max_tokens": 256}

    def fn():
        calls = c.chat(body, REQUEST_S)["choices"][0]["message"].get("tool_calls") or []
        if not calls:
            return False, "no tool call"
        name, args = calls[0]["function"]["name"], calls[0]["function"].get("arguments")
        if name != "get_weather":
            return False, f"wrong tool {name}"
        try:
            parsed = json.loads(args)
        except (TypeError, ValueError):
            parsed = None
        if not isinstance(parsed, dict) or "city" not in parsed:
            return False, f"bad arguments {args}"
        return True, f"get_weather {args}"

    return _run("tool_call", True, fn)


def check_stream_tool(c, model) -> Check:
    body = {"model": model, "messages": [{"role": "user", "content": "What is the weather in Paris? Use the get_weather tool."}],
            "tools": TOOLS, "tool_choice": "auto", "max_tokens": 256}

    def fn():
        calls: dict[int, dict] = {}
        finish = None
        for chunk in c.stream(body, REQUEST_S):
            for choice in chunk.get("choices") or []:
                finish = choice.get("finish_reason") or finish
                for frag in (choice.get("delta") or {}).get("tool_calls") or []:
                    slot = calls.setdefault(frag.get("index", 0), {"name": "", "arguments": ""})
                    fn_part = frag.get("function") or {}
                    slot["name"] += fn_part.get("name") or ""
                    slot["arguments"] += fn_part.get("arguments") or ""
        if 0 not in calls:
            return False, "no tool call delta"
        name, args = calls[0]["name"], calls[0]["arguments"]
        if name != "get_weather":
            return False, f"wrong tool {name}"
        try:
            parsed = json.loads(args)
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            return False, f"bad arguments {args}"
        if finish != "tool_calls":
            return False, f"finish_reason {finish}"
        return True, f"get_weather {args}"

    return _run("stream_tool", True, fn)


def check_reasoning_split(c, model) -> Check:
    body = {"model": model, "messages": [{"role": "user", "content": "What is 2+2? Reply with the number only."}], "max_tokens": 1024}

    def fn():
        msg = c.chat(body, REQUEST_S)["choices"][0]["message"]
        content = msg.get("content") or ""
        if "<think>" in content or "</think>" in content:
            return False, "<think> in content"
        if msg.get("reasoning_content"):
            return True, "reasoning_content separate"
        return True, "no reasoning in content"

    return _run("reasoning_split", True, fn)


def check_parallel_tools(c, model) -> Check:
    body = {"model": model, "messages": [{"role": "user", "content": "What is the weather in Paris and in Tokyo? Call get_weather once per city, both in this reply."}],
            "tools": TOOLS, "parallel_tool_calls": True, "max_tokens": 256}

    def fn():
        calls = c.chat(body, REQUEST_S)["choices"][0]["message"].get("tool_calls") or []
        cities, unparsed = set(), 0
        for call in calls:
            try:
                cities.add(json.loads(call["function"]["arguments"]).get("city"))
            except (KeyError, TypeError, ValueError, AttributeError):
                unparsed += 1
        cities.discard(None)
        note = f", {unparsed} unparsable" if unparsed else ""
        return len(calls) >= 2 and len(cities) >= 2, f"{len(calls)} tool calls{note}"

    return _run("parallel_tools", False, fn)


def _filler(chars: int) -> str:
    out, n, size = [], 1, 0
    while size < chars:
        line = f"line {n}: the quick brown fox jumps over the lazy dog\n"
        out.append(line)
        size += len(line)
        n += 1
    return "".join(out)[:chars]


def check_needle(c, model, ctx) -> Check:
    total = int(THRESHOLDS["needle_fill"] * ctx * 3)
    question = "What is the secret code? Reply with the code only."
    needle = "the secret code is ZEBRA-4417\n"
    room = total - len(needle) - len(question) - 1
    filler = _filler(max(room, 0))
    at = int(len(filler) * 0.3)
    content = filler[:at] + needle + filler[at:] + "\n" + question
    body = {"model": model, "messages": [{"role": "user", "content": content}], "max_tokens": 32}

    def fn():
        reply = c.chat(body, NEEDLE_S)["choices"][0]["message"].get("content") or ""
        if "ZEBRA-4417" in reply:
            return True, f"found at ctx {ctx}"
        return False, f"not found at ctx {ctx}: {reply[:80]}"

    return _run("needle", True, fn)


def check_cancel(c, model) -> Check:
    def fn():
        it = c.stream({"model": model, "messages": [{"role": "user", "content": "Count from 1 to 2000, one number per line."}],
                       "max_tokens": 4000}, REQUEST_S)
        try:
            next(it)
        finally:
            it.close()
        limit = THRESHOLDS["after_cancel_s"]
        try:
            reply = c.chat({"model": model, "messages": [{"role": "user", "content": "Say ok."}], "max_tokens": 8}, limit)
        except Exception as e:
            return False, f"no reply within {limit}s after cancel: {e}"
        if reply.get("choices"):
            return True, "answered after cancel"
        return False, f"no reply within {limit}s after cancel: no choices"

    return _run("cancel", True, fn)


def check_cache(c, model) -> Check:
    first = [{"role": "user", "content": _filler(60000) + "\nHow many lines are above? Answer with a number."}]
    second = first + [{"role": "assistant", "content": "Noted."},
                      {"role": "user", "content": "What is the first line? Reply with it only."}]

    def fn():
        t1 = c.ttft({"model": model, "messages": first, "max_tokens": 16}, REQUEST_S)
        t2 = c.ttft({"model": model, "messages": second, "max_tokens": 16}, REQUEST_S)
        return t2 <= THRESHOLDS["cache_ratio"] * t1, f"turn one {t1:.2f}s, turn two {t2:.2f}s"

    return _run("cache", True, fn)


def check_speed(c, model) -> Check:
    body = {"model": model, "messages": [{"role": "user", "content": "Write three sentences about the sea."}],
            "max_tokens": 128, "stream_options": {"include_usage": True}}

    def fn():
        t0 = time.monotonic()
        t1 = t2 = None
        usage = None
        for chunk in c.stream(body, REQUEST_S):
            now = time.monotonic()
            choices = chunk.get("choices") or [{}]
            if t1 is None and (choices[0].get("delta") or {}).get("content"):
                t1 = now
            t2 = now
            if chunk.get("usage"):
                usage = chunk["usage"]
        if not usage or t1 is None:
            return False, "no usage"
        prefill = round(usage["prompt_tokens"] / max(t1 - t0, 1e-9))
        decode = round(usage["completion_tokens"] / max(t2 - t1, 1e-9))
        return True, f"prefill {prefill} tok/s, decode {decode} tok/s"

    return _run("speed", False, fn)
