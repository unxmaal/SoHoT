"""Knobs of drill memory (#2322)."""
from harness.knobs.base import _k

KNOBS = [
    _k("drill_cap_gib", ["harness/drill_memory.py:CAP_GIB"], [8.0, 16.0, 24.0], unit="GiB",
       note="most memory the hostile drill holds, models and ballast together, whatever pressure shows (#2322)"),
    _k("drill_check_s", ["harness/drill_memory.py:CHECK_S"], [0.5, 1.0], unit="s",
       note="seconds between the hostile drill's looks at pressure and free memory, held to at most 1 s (#2322)"),
    _k("drill_floor_gib", ["harness/drill_memory.py:FLOOR_GIB"], [8.0, 16.0, 24.0], unit="GiB",
       note="free memory the hostile drill never allocates or loads past; at it, it stops growing and holds (#2322)"),
    _k("drill_margin_gib", ["harness/drill_memory.py:MARGIN_GIB"], [1.0, 2.0, 3.0, 4.0], unit="GiB",
       note="free memory above the hostile drill's floor that its own loading and growing leave, so its hold outlasts drift until a watchdog wake; more is safer (#2573)"),
    _k("drill_min_cap_gib", ["harness/drill_memory.py:MIN_CAP_GIB"], [16.0, 20.0, 24.0], unit="GiB",
       note="least cap the hostile drill starts with: free memory must cover floor + this, and serving's leftover less the floor must too (#2546)"),
    _k("drill_step_gib", ["harness/drill_memory.py:STEP_GIB"], [0.25, 0.5, 1.0], unit="GiB",
       note="memory one growth step of the hostile drill adds, held to at most 1 GiB (#2322)"),
]

_WHY = "the drill only limits what it hurts the machine with; no measurement loses a case to it (#2322)"

NEVER_CUTS = {
    "harness/drill_memory.py:FLOOR_GIB": _WHY,
}

NOT_GATING = {
    "harness/drill_memory.py:HARD_CHECK_S": "the fixed ceiling the check knob is held to, not a value to sweep; the owner's rule is a look at least once a second (#2322)",
    "harness/drill_memory.py:HARD_STEP_GIB": "the fixed ceiling the step knob is held to, not a value to sweep; the owner's rule is steps of at most 1 GiB (#2322)",
}
