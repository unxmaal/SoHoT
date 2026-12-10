"""Knobs of serving probe (#2320)."""

from harness.knobs.base import _k

KNOBS = [
    _k("probe_image_every", ["harness/serving_probe.py:IMAGE_EVERY_S"], [1800.0, 3600.0, 7200.0], unit="s",
       note="seconds between the serving probe's image attempts; a real client job queues like the probe's and preempts "
            "batch work, so a pass every few minutes would pause measurements each time; other lanes run every pass "
            "(#2322)"),
]

NEVER_CUTS = {
    "harness/serving_probe.py:IMAGE_EVERY_S": "only paces how often the probe asks for an image; a skipped pass writes no row, so nothing is cut from a measurement (#2322)",
}

NOT_GATING = {
    "harness/serving_probe.py:LIMIT_S": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2320)",
    "harness/serving_probe.py:OUTAGE_S": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2320)",
    "harness/serving_probe.py:PING_S": "only decides which words the probe writes for errno 65 (blocked or unreachable); every lane still fails the same way (#2338)",
    "harness/serving_probe.py:DIGEST_CHARS": "how many characters of the probe file digest a row names, for the stale-copy line; no lane behaves differently (#2409)",
    "harness/serving_probe.py:EVIDENCE_CHARS[answer]": "a cap on the text a failed row records for diagnosis, not on what any lane does (#2404)",
    "harness/serving_probe.py:EVIDENCE_CHARS[planted]": "a cap on the text a failed row records for diagnosis, not on what any lane does (#2404)",
    "harness/serving_probe.py:EVIDENCE_CHARS[served]": "a cap on the text a failed row records for diagnosis, not on what any lane does (#2404)",
    "harness/serving_probe.py:POLL_S": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2320)",
    "harness/serving_probe.py:REASON_CHARS": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2320)",
    "harness/serving_probe.py:REPO_STEP_S": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2328)",
    "harness/serving_probe.py:SHIP_BATCH": "the probe only measures whether a lane serves; this sets how long or how much it asks, not what any lane does (#2320)",
}
