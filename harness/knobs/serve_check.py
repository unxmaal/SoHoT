"""Knobs of serve check (#soh-os1.23)."""

KNOBS = []

NOT_GATING = {
    "harness/serve_check.py:REQUEST_S": "bounds one serve-check request; the check reports the failure and decides nothing else (#soh-os1.23)",
    "harness/serve_check.py:NEEDLE_S": "bounds the long-context needle request; the check reports the failure and decides nothing else (#soh-os1.23)",
    "harness/serve_check.py:THRESHOLDS[json_tries]": "an acceptance bar the owner set (A12); serve-check reports against it and tunes nothing (#soh-os1.23)",
    "harness/serve_check.py:THRESHOLDS[needle_fill]": "an acceptance bar the owner set (A12); serve-check reports against it and tunes nothing (#soh-os1.23)",
    "harness/serve_check.py:THRESHOLDS[cache_ratio]": "an acceptance bar the owner set (A12); serve-check reports against it and tunes nothing (#soh-os1.23)",
    "harness/serve_check.py:THRESHOLDS[after_cancel_s]": "an acceptance bar the owner set (A12); serve-check reports against it and tunes nothing (#soh-os1.23)",
}
