"""Knobs of backlog trim (#2471)."""
from harness.knobs.base import _k

KNOBS = [
    _k("backlog_min_gb", ["harness/backlog_trim.py:MIN_GB"], [1, 1.5, 2], unit="GB",
       note="weights under this size are dropped whatever the name claims: a 1-bit 8B is 1.2 GB, a 4B at 4-bit about 2.5 (#2471)"),
    _k("backlog_min_params_b", ["harness/backlog_trim.py:MIN_PARAMS_B"], [2, 4, 7], unit="B",
       note="parameters under which a screened code candidate is dropped from the measure queue; the incumbent is 35B (#2471)"),
    _k("backlog_same_size", ["harness/backlog_trim.py:SAME_SIZE"], [0.7, 0.85, 1.0], unit="share",
       note="a newer generation supersedes an older at no less than this share of its parameters (#2471)"),
]

NOT_GATING = {
    "harness/backlog_trim.py:record->ms.survivors(limit)": "a million rows is no limit: it reads every survivor and drops none by count (#2471)",
}
