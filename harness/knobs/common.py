"""Knobs of common (#2634)."""

KNOBS = []

NOT_GATING = {
    "harness/commands/common.py:CLEANUP_RETRY_S": "a store blip's pause before a cleanup retries, in a finally that must not change the exit; it gates no outcome (#2634)",
}
