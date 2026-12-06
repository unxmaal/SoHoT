"""Knobs of drill (#2322)."""
from harness.knobs.base import _k

KNOBS = [
    _k("drill_call_wait_s", ["harness/drill.py:CALL_WAIT_S"], [60.0, 120.0, 300.0], unit="s",
       note="seconds the hostile drill waits for one real client call on a pinned lane (#2322)"),
    _k("drill_deadline_s", ["harness/drill.py:DEADLINE_S"], [600.0, 1200.0, 2400.0], unit="s",
       note="seconds from its start the hostile drill stops itself (#2322)"),
    _k("drill_flood_max", ["harness/drill.py:FLOOD_MAX"], [100, 300, 1000],
       note="requests the hostile drill's flood sends at most (#2322)"),
    _k("drill_flood_s", ["harness/drill.py:FLOOD_S"], [60.0, 120.0, 300.0], unit="s",
       note="seconds the hostile drill floods the gateway with purpose=eval requests at most (#2322)"),
    _k("drill_flood_workers", ["harness/drill.py:FLOOD_WORKERS"], [2, 4, 8],
       note="threads that send the hostile drill's flood (#2322)"),
    _k("drill_free_wait_s", ["harness/drill.py:FREE_WAIT_S"], [120.0, 600.0, 1800.0], unit="s",
       note="seconds the hostile drill waits for free memory to reach floor + cap after stage 0 before it refuses to start (#2356)"),
    _k("drill_load_wait_s", ["harness/drill.py:LOAD_WAIT_S"], [120.0, 300.0, 600.0], unit="s",
       note="seconds the hostile drill's first stage waits for the router to hold the model it loads (#2322)"),
]

_WHY = "the drill stops itself at this bound by design and measures nothing, so no measurement loses a case to it (#2322)"

NEVER_CUTS = {
    "harness/drill.py:CALL_WAIT_S": _WHY,
    "harness/drill.py:FLOOD_S": _WHY,
    "harness/drill.py:LOAD_WAIT_S": _WHY,
}

NOT_GATING = {
    "harness/drill.py:ANSWER_TOKENS": "it caps how long an answer to a flood request or a client call may be; the call is judged on whether it answered, not on what (#2322)",
    "harness/drill.py:BEAT_S": "it paces how often progress.json is rewritten while the drill holds; nothing is decided by it (#2322)",
    "harness/drill.py:FREE_CHECK_S": "it only sets how often the stage 0 wait looks at free memory; nothing is dropped by it (#2356)",
}
