"""Knobs of holdout sources (#2249)."""
from harness.knobs.base import _k

KNOBS = [
    _k("holdout_sources_date_gap", ["harness/holdout_sources.py:DATE_GAP"], [0.15, 0.25, 0.35],
       note="how much more the incumbent passes a dated source's older half than its newer half before it is rejected as memorised (#2249)"),
    _k("holdout_sources_min_dated", ["harness/holdout_sources.py:MIN_DATED"], [6, 8, 12],
       note="fewest dated rows on each side of the median date before the date gap is read (#2249)"),
    _k("holdout_sources_min_probed", ["harness/holdout_sources.py:MIN_PROBED"], [3, 5, 10],
       note="fewest recall-probed rows before the verbatim share is read (#2249)"),
    _k("holdout_sources_min_rows", ["harness/holdout_sources.py:MIN_ROWS"], [10, 20, 40],
       note="fewest sampled rows a pass rate is read from before saturation is judged (#2249)"),
    _k("holdout_sources_recall_hits", ["harness/holdout_sources.py:RECALL_HITS"], [0.1, 0.2, 0.3],
       note="share of probed rows continued verbatim before a source is rejected as memorised (#2249)"),
    _k("holdout_sources_registry_timeout_s", ["harness/holdout_sources.py:REGISTRY_TIMEOUT_S"], [10, 20, 40], unit="s",
       note="seconds a dataset registry search waits before the query reports nothing (#2249)"),
    _k("holdout_sources_search_limit", ["harness/holdout_sources.py:SEARCH_LIMIT"], [5, 10, 20],
       note="datasets read per lane query from the registry (#2249)"),
    _k("holdout_sources_weaker_gap", ["harness/holdout_sources.py:WEAKER_GAP"], [0.05, 0.1, 0.2],
       note="how far under the incumbent a known-weaker model must score for the source to discriminate (#2249)"),
]
