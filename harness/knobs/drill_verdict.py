"""Knobs of drill verdict (#2322)."""
from harness.knobs.base import _k

KNOBS = [
    _k("drill_after_s", ["harness/drill_verdict.py:AFTER_S"], [900.0, 1800.0, 3600.0], unit="s",
       note="seconds after the run its verdict still waits on probe and watchdog rows (#2322)"),
]

NEVER_CUTS = {
    "harness/drill_verdict.py:AFTER_S": "it only sets how long the verdict waits for rows; nothing is dropped by it (#2322)",
}
