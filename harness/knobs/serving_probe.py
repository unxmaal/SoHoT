"""Knobs of serving probe (#2320)."""

KNOBS = []

NOT_GATING = {
    "harness/serving_probe.py:LIMIT_S": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2320)",
    "harness/serving_probe.py:OUTAGE_S": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2320)",
    "harness/serving_probe.py:POLL_S": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2320)",
    "harness/serving_probe.py:REASON_CHARS": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2320)",
    "harness/serving_probe.py:REPO_STEP_S": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2328)",
    "harness/serving_probe.py:SHIP_BATCH": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2320)",
}
