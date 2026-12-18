"""Knobs of capacity (#2415)."""
from harness.knobs.base import _k

KNOBS = [
    _k("capacity_stale", ["harness/capacity.py:STALE_S"], [300.0, 600.0, 1800.0], unit="s",
       note="seconds past which serving's capacity.json counts as missing and evals see 0 leftover; the watchdog rewrites it every wake (#2415)"),
    _k("capacity_starve_alert", ["harness/capacity.py:STARVE_ALERT_S"], [3600.0, 10800.0, 21600.0], unit="s",
       note="seconds evals may have no usable leftover from capacity.json before Needs-you names it (#2415)"),
    _k("fseventsd_fresh", ["harness/fseventsd.py:FRESH_S"], [900, 1800, 3600], unit="s",
       note="seconds a reading may be old and still raise the RUNAWAY Needs-you item (#2477)"),
    _k("fseventsd_ps", ["harness/fseventsd.py:PS_TIMEOUT_S"], [2.0, 5.0, 15.0], unit="s",
       note="seconds one ps call for fseventsd may take before the reading is a failure (#2477)"),
    _k("fseventsd_runaway", ["harness/fseventsd.py:RUNAWAY_BYTES"], [2147483648, 4294967296, 8589934592], unit="bytes",
       note="resident bytes of fseventsd from which it is RUNAWAY and Needs-you asks the owner to restart it after saving evidence (#2477)"),
    _k("fseventsd_warn", ["harness/fseventsd.py:WARN_BYTES"], [536870912, 1073741824, 2147483648], unit="bytes",
       note="resident bytes of fseventsd from which Needs-you and soh serving say WARN; a short rise that drains by itself is below it (#2477)"),
]

NEVER_CUTS = {
    "harness/capacity.py:STARVE_ALERT_S": "paces the Needs-you line for starved evals; the starved jobs are held by the contention gate, which records the cut",
    "harness/fseventsd.py:WARN_BYTES": "grades a reading for display and Needs-you; no work waits on the grade",
    "harness/fseventsd.py:RUNAWAY_BYTES": "grades a reading for display and Needs-you; no work waits on the grade",
    "harness/fseventsd.py:FRESH_S": "ages out a reading from Needs-you; it drops no work",
}

NOT_GATING = {
    "harness/fseventsd.py:OK_BYTES": "the usual-size mark only words the soh serving line; no verdict reads it (#2477)",
    "harness/fseventsd.py:MIN_GAP_S": "spaces recorded readings for the growth rate; a gate reads the newest reading either way (#2477)",
    "harness/fseventsd.py:HISTORY_S": "trims old readings from the history file; no verdict reads past RATE_WINDOW_S (#2477)",
    "harness/fseventsd.py:RATE_WINDOW_S": "spans the growth rate shown beside a reading; no verdict reads it (#2477)",
}
