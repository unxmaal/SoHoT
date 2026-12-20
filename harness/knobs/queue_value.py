"""Knobs of queue value (#2481)."""
from harness.knobs.base import _k

KNOBS = [
    _k("measure_min_key", ["harness/queue_value.py:MIN_KEY_PER_H"], [5e-05, 0.0001, 0.0002], unit="cells/GPU-h",
       note="expected net gain per cell per GPU-hour under which a measure row is dropped; 0.0001 keeps every row of release 265 above 0.0001/h, including Nemotron-3.5-Bolt-74B at 0.0008, and drops the zero-gain tail (#2481)"),
    _k("measure_nonmodel_share", ["harness/nonmodel_share.py:SHARE"], [0, 0.25, 0.5], unit="share",
       note="share of each cycle's measure window held for non-model candidates (methods, and any kind declared in harness/nonmodel_share.py), unused share returned to models (#2511)"),
    _k("queue_max_age_days", ["harness/queue_value.py:MAX_AGE_D"], [7, 14, 28], unit="d",
       note="days a candidate may wait in one stage before it leaves the queue as a cut; the field moves fast, 14 is the owner's figure (#2481)"),
]

NOT_GATING = {
    "harness/nonmodel_share.py:Plan.unused_s": "a report field naming the share left to models; nothing branches on it (#2511)",
}
