"""Knobs of queue value (#2481)."""
from harness.knobs.base import _k

KNOBS = [
    _k("measure_min_key", ["harness/queue_value.py:MIN_KEY_PER_H"], [5e-05, 0.0001, 0.0002], unit="cells/GPU-h",
       note="expected net gain per cell per GPU-hour under which a measure row is dropped; 0.0001 keeps every row of release 265 above 0.0001/h, including Nemotron-3.5-Bolt-74B at 0.0008, and drops the zero-gain tail (#2481)"),
    _k("measure_model_max_gb", ["harness/model_cost.py:MAX_GB"], [20, 40, 80], unit="GiB",
       note="weights on disk above which a model is measured only with a strong prior or an owner request (soh owner-ask), so a 70B-class fetch and best-of run does not hold the measure step for a day; a method or harness is sized by its base (#2576, #2584)"),
    _k("measure_model_max_min", ["harness/model_cost.py:MAX_MIN"], [600, 1200, 2400], unit="minutes",
       note="fetch plus GPU minutes above which a model is measured only with a strong prior or an owner request, a method or harness by its own GPU minutes; 1200 is the 20 h a 35B best-of measure held the step for, and release 297 prices fresh models at 700 to 5700 (#2576, #2584)"),
    _k("measure_model_strong_posterior", ["harness/model_cost.py:STRONG_POSTERIOR"], [0.7, 0.8, 0.9], unit="share",
       note="screen posterior at or above which a model over a cost ceiling is measured anyway (#2576)"),
    _k("measure_nonmodel_share", ["harness/nonmodel_share.py:SHARE"], [0.5, 0.75, 0.9], unit="share",
       note="share of each cycle's measure window held for non-model candidates (methods, harnesses, and any kind declared in harness/nonmodel_share.py); models are capped at the rest, and share nothing fills stays idle, owner direction, 0 turns the split and the model cap off (#2576, was 0.25 handed back to models, #2511)"),
    _k("queue_max_age_days", ["harness/queue_value.py:MAX_AGE_D"], [7, 14, 28], unit="d",
       note="days a candidate may wait in one stage before it leaves the queue as a cut; the field moves fast, 14 is the owner's figure (#2481)"),
]

NOT_GATING = {
    "harness/nonmodel_share.py:Plan.unused_s": "a report field naming the share left to models; nothing branches on it (#2511)",
}
