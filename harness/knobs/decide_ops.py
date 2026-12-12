"""Knobs of decide ops (#2434)."""

KNOBS = []

NOT_GATING = {
    "evals/decide_ops.py:MAX_CHOICE": "sizes the case set the builder writes; no served model's outcome reads it (#2434)",
    "evals/decide_ops.py:MAX_CONTEXT": "sizes the case set the builder writes; no served model's outcome reads it (#2434)",
    "evals/decide_ops.py:MIN_SHARED": "sizes the case set the builder writes; no served model's outcome reads it (#2434)",
    "evals/decide_ops.py:WANT[error_rule_fix]": "sizes the case set the builder writes; no served model's outcome reads it (#2434)",
    "evals/decide_ops.py:WANT[negative_entry]": "sizes the case set the builder writes; no served model's outcome reads it (#2434)",
    "evals/decide_ops.py:WANT[owner_decision]": "sizes the case set the builder writes; no served model's outcome reads it (#2434)",
    "evals/decide_ops.py:WANT[routine_flag]": "sizes the case set the builder writes; no served model's outcome reads it (#2434)",
    "evals/decide_ops.py:WANT[routine_ok]": "sizes the case set the builder writes; no served model's outcome reads it (#2434)",
}
