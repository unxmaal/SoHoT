"""Knobs of serving update (#2553)."""
from harness.knobs.base import _k

KNOBS = [
    _k("serving_update_idle_wait", ["harness/serving_update.py:IDLE_WAIT_S"], [300.0, 900.0, 1800.0], unit="s",
       note="how long a serving update, or a deploy that moves the serving home, waits for a running update or for the gateway and the machine lock to go idle before it refuses with nothing stopped (#2553)"),
]

NOT_GATING = {
    "harness/serving_update.py:POLL_S": "seconds between looks at the gateway while a serving move waits for it to go idle; the wait's end is IDLE_WAIT_S",
}
