"""Knobs of queue value (#2481)."""
from harness.knobs.base import _k

KNOBS = [
    _k("measure_min_key", ["harness/queue_value.py:MIN_KEY_PER_H"], [5e-05, 0.0001, 0.0002], unit="cells/GPU-h",
       note="expected net gain per cell per GPU-hour under which a measure row is dropped; 0.0001 keeps every row of release 265 above 0.0001/h, including Nemotron-3.5-Bolt-74B at 0.0008, and drops the zero-gain tail (#2481)"),
    _k("queue_max_age_days", ["harness/queue_value.py:MAX_AGE_D"], [7, 14, 28], unit="d",
       note="days a candidate may wait in one stage before it leaves the queue as a cut; the field moves fast, 14 is the owner's figure (#2481)"),
]
