"""Knobs of drill live (#2322)."""
from harness.knobs.base import _k  # noqa: F401

KNOBS: list = []

NOT_GATING = {
    "harness/drill_live.py:FLOOD_TIMEOUT_S": "the wait for one flood request; a request that times out counts as unanswered and the flood goes on (#2322)",
}
