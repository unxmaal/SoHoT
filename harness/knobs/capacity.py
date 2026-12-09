"""Knobs of capacity (#2415)."""
from harness.knobs.base import _k

KNOBS = [
    _k("capacity_stale", ["harness/capacity.py:STALE_S"], [300.0, 600.0, 1800.0], unit="s",
       note="seconds past which serving's capacity.json counts as missing and evals see 0 leftover; the watchdog rewrites it every wake (#2415)"),
    _k("capacity_starve_alert", ["harness/capacity.py:STARVE_ALERT_S"], [3600.0, 10800.0, 21600.0], unit="s",
       note="seconds evals may have no usable leftover from capacity.json before Needs-you names it (#2415)"),
]

NEVER_CUTS = {
    "harness/capacity.py:STARVE_ALERT_S": "paces the Needs-you line for starved evals; the starved jobs are held by the contention gate, which records the cut",
}
