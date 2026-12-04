"""Knobs of holdout sample (#2257)."""
from harness.knobs.base import _k

KNOBS = [
    _k("holdout_sample_fetch_timeout_s", ["harness/holdout_sample.py:FETCH_TIMEOUT_S"], [10.0, 20.0, 40.0], unit="s",
       note="seconds a datasets-server row fetch waits before the sample reports nothing for the source (#2257)"),
    _k("holdout_sample_fresh_days", ["harness/holdout_sample.py:SAMPLE_FRESH_DAYS"], [7, 14, 30], unit="days",
       note="days a source's sample stays current before the night job draws it again (#2257)"),
    _k("holdout_sample_hours", ["scripts/launchd.sh:HOLDOUT_SAMPLE_HOURS"], [2],
       note="local hour the holdout-sample unit runs (#2257)"),
    _k("holdout_sample_max_answer_chars", ["harness/holdout_sample.py:MAX_ANSWER_CHARS"], [100, 200, 400],
       note="longest answer a sampled extract row may have; a longer one is not a copy-the-answer case (#2257)"),
    _k("holdout_sample_rows", ["harness/holdout_sample.py:SAMPLE_ROWS"], [20, 40, 80],
       note="rows read from a pending source per night sample; the incumbent and the reference each answer them (#2257)"),
    _k("holdout_sample_sources", ["harness/holdout_sample.py:SAMPLE_SOURCES"], [2, 4, 8],
       note="sources one night's holdout sample draws; the rest wait for the next night (#2257)"),
]

NOT_GATING = {
    "harness/holdout_sample.py:DRAFT_TIMEOUT_S": "the agent that builds a draft importer PR gates no outcome: a run past it is killed and its worktree kept for the owner (#2257)",
    "harness/holdout_sample.py:DAY_S": "seconds in a day, the unit of the sample's freshness knob (#2257)",
    "harness/holdout_sample.py:draft_pr->run(timeout)": "a git fetch before the agent starts: a timeout ends the run before any model or pull request (#2257)",
    "harness/holdout_sample.py:draft_pr->run(timeout)#2": "a git worktree add before the agent starts: a timeout ends the run before any model or pull request (#2257)",
}

NEVER_CUTS = {
    "scripts/launchd.sh:HOLDOUT_SAMPLE_HOURS": "the hour the holdout-sample unit starts; a schedule cuts no work (#2257)",
}
