"""Date helpers."""
from __future__ import annotations

from datetime import date


def days_between(a: str, b: str) -> int:
    return abs((date.fromisoformat(b) - date.fromisoformat(a)).days) + 1
