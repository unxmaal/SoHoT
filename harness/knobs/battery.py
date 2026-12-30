"""Knobs of battery (#soh-os1.57)."""

KNOBS = []

NOT_GATING = {
    "harness/battery.py:GRADE_S": "bounds one grader run; a grader past it fails its task and nothing is tuned from it (#soh-os1.57)",
    "harness/battery.py:PI_RUN_S": "bounds one pi run; a run past it fails its task and nothing is tuned from it (#soh-os1.57)",
    "harness/battery.py:ADEQUATE[ornith-35b]": "the owner's adequacy bar (A3); the battery reports against it and tunes nothing (#soh-os1.57)",
}
