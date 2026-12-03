"""Knobs of labs (#2287)."""
from harness.knobs.base import _k

KNOBS = [
    _k("top_labs_lookback_days", ["harness/labs.py:LOOKBACK_DAYS"], [7, 14, 21, 30], unit="days",
       note="days back a top lab's release counts as new (#2287)"),
]
