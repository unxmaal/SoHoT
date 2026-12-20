"""Knobs of idea yield."""
from harness.knobs.base import _k

KNOBS = [
    _k("idea_yield_window_days", ["harness/idea_yield.py:WINDOW_DAYS"], [3, 7, 14, 28],
       note="days of an idea source's proposals the yield counts; a source with a full window and none routed is retired (#2510)"),
]

NEVER_CUTS = {
    "harness/idea_yield.py:WINDOW_DAYS": "the span a yield is counted over and the age a source must reach before it can be retired; it drops no work",
}
