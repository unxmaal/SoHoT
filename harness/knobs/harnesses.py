"""Knobs of harnesses (#2509)."""

KNOBS = []

NOT_GATING = {
    "harness/harnesses.py:Cost.cloud_tokens": "a measured cost recorded on the row, never a limit that stops or fails a case (#2509)",
    "harness/harnesses.py:Cost.local_tokens": "a measured cost recorded on the row, never a limit that stops or fails a case (#2509)",
    "harness/harnesses.py:Cost.wall_s": "a measured cost recorded on the row, never a limit that stops or fails a case (#2509)",
    "evals/harness_jail.py:LOG_TAIL": "the tail of a child's output kept for a failure's detail, never a limit on the run (#2509)",
}
