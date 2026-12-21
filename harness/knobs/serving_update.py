"""Knobs of serving update (#2553)."""
from harness.knobs.base import _k

KNOBS = [
    _k("serving_update_after_deploy", ["harness/serving_update.py:AFTER_DEPLOY"], [0, 1],
       note="1 makes a deploy run the serving update after its switch; 0 leaves the serving home to the owner (#2553)"),
    _k("serving_update_idle_wait", ["harness/serving_update.py:IDLE_WAIT_S"], [300.0, 900.0, 1800.0], unit="s",
       note="how long the serving update waits for the gateway and the machine lock to go idle before it refuses with nothing stopped (#2553)"),
]

NOT_GATING = {
    "harness/serving_update.py:POLL_S": "seconds between looks at the gateway while the update waits for it to go idle; the wait's end is IDLE_WAIT_S",
}

NEVER_CUTS = {
    "harness/serving_update.py:AFTER_DEPLOY": "chooses whether a deploy runs the update at all; it limits no amount of work",
}
