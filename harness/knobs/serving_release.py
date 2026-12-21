"""Knobs of serving release (#2553)."""
KNOBS = []

NOT_GATING = {
    "harness/serving_release.py:_commits_behind->subprocess.run(timeout)": "a status read: a git count that times out prints the commit count as unknown and decides nothing",
}
