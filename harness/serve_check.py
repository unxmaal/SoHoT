"""serving contract checks for agent models (#soh-os1.23)."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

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
        raise NotImplementedError

    def chat(self, body: dict, timeout: float) -> dict:
        raise NotImplementedError

    def stream(self, body: dict, timeout: float) -> Iterator[dict]:
        raise NotImplementedError

    def ttft(self, body: dict, timeout: float) -> float:
        raise NotImplementedError


def _post(url, body, headers, stream, timeout):
    raise NotImplementedError


def _run(name: str, gating: bool, fn) -> Check:
    raise NotImplementedError


def run_all(c, model, ctx) -> list[Check]:
    raise NotImplementedError


def verdict(checks) -> bool:
    return all(c.ok for c in checks if c.gating)
