"""Knobs of reddit (#2247)."""

KNOBS = []

NOT_GATING = {
    "harness/reddit.py:MIN_GAP_S": "spacing that keeps requests under reddit's 100 per minute; no outcome rides on it (#2247)",
    "harness/reddit.py:TOKEN_SLACK_S": "seconds before a token's end that it is replaced; a read that races the end is retried on 401 (#2247)",
}
