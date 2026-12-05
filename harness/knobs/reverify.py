"""Knobs of reverify (#2229)."""

KNOBS = []

NOT_GATING = {
    "harness/incumbent_fill.py:RETRY_S": "how long a failed or cancelled fill of the same cases waits before it is queued again; it decides no verdict, only when a measurement is retried (#2229)",
    "harness/reverify.py:REPEAT_MAX": "how many re-runs for the same unchanged cases gap are queued before reverify stops and Needs-you says so; it decides no verdict (#2242)",
}
