"""Knobs of reverify (#2229)."""

KNOBS = []

NOT_GATING = {
    "harness/incumbent_fill.py:RETRY_S": "how long a failed or cancelled fill of the same cases waits before it is queued again; it decides no verdict, only when a measurement is retried (#2229)",
}
