"""Knobs of merge gate (#2110)."""
from harness.knobs.base import _k

KNOBS = [
    _k("merge_gate_age_cap", ["harness/merge_gate.py:AGE_CAP_S"], [7200.0, 10800.0, 21600.0], unit="s",
       note="A pull request that has waited this long is tested in order of age whatever it selects, so shortest-first never starves a long suite (#2614)"),
    _k("merge_gate_call_wait", ["harness/merge_gate.py:CALL_WAIT_S"], [240, 480, 540], unit="s",
       note="how long a --pr call waits for its verdict before it reports the queue position and returns; an agent's tool call is cut at 600 s (#2263)"),
    _k("merge_gate_main_wait", ["harness/merge_gate.py:MAIN_WAIT_S"], [1800.0, 3600.0, 7200.0], unit="s",
       note="Main's tip is tested after the open pull requests until its commit is this old; then it goes first, so the newest main commit has a whole-suite verdict within this plus one tree and its own run (#2303)"),
    _k("merge_gate_pass_budget", ["harness/merge_gate.py:PASS_BUDGET_S"], [3600.0, 7200.0, 14400.0], unit="s",
       note="One merge gate pass tests trees for this long, then yields the cpu queue to the jobs that wait; its untested trees stay queued for the next pass and main's tip is still tested (#2622)"),
    _k("merge_gate_retries", ["harness/merge_gate.py:RETRY_MAX"], [3], unit="passes",
       note="Passes that start a tree and die before its verdict before the deploy poll stops queueing another for it; the Needs-you button still can (#2140)"),
    _k("merge_gate_step_ceiling", ["harness/merge_gate.py:STEP_CEILING_S"], [7200, 14400, 21600], unit="s",
       note="The most one step of the local merge gate is given, whatever its recent runs say (#2606)"),
    _k("merge_gate_step_growth", ["harness/merge_gate.py:STEP_GROWTH"], [1.5, 2.0, 3.0], unit="x",
       note="A step cut for time is given this many times the budget it was cut at next time, up to the ceiling, until it passes (#2625)"),
    _k("merge_gate_step_history", ["harness/merge_gate.py:STEP_HISTORY"], [5, 10, 20], unit="runs",
       note="How many passing runs of each step the gate keeps to size its next budget from (#2606)"),
    _k("merge_gate_step_margin", ["harness/merge_gate.py:STEP_MARGIN"], [2.0, 3.0, 4.0], unit="x",
       note="A step is given this many times the longest of its recent passing runs, between the floor and the ceiling; a full-suite Postgres run under load took over twice its quiet time (#2606)"),
    _k("merge_gate_step_timeout", ["harness/merge_gate.py:STEP_TIMEOUT_S"], [3600.0], unit="s",
       note="The least one step of the local merge gate (the suite, the Postgres suite, one module's mutation run) is given before it is cut; a step cut posts error, not failure (#2110) (#2606)"),
    _k("merge_gate_wait", ["harness/merge_gate.py:WAIT_S", "harness/merge_gate.py:run_pass(wait)", "harness/merge_gate.py:_pass(wait)"], [3600.0, 7200.0, 14400.0], unit="s",
       note="how long a --pr call waits for the lock another pass holds (#2206)"),
    _k("merge_gate_worktree_timeout", ["harness/merge_gate.py:WORKTREE_TIMEOUT_S"], [900.0, 1800.0, 3600.0], unit="s",
       note="Deadline of one git worktree add or remove of the gate's tree, owned by the pass that runs it; cut, the add is cleared and tried once more, then the pass posts error. A full checkout under load outran the 60 s network timeout (#2578)"),
]

NOT_GATING = {
    "harness/merge_gate.py:DESCRIPTION_MAX": "GitHub's own limit on a status description; the tree a verdict names sits in its first 45 characters, so the cut drops only the closing words (#2110)",
    "harness/merge_gate.py:LOCK_POLL_S": "how often a waiting call retries the lock; no verdict reads it (#2206)",
    "harness/merge_gate.py:_stop_cluster->subprocess.run(timeout)": "a cluster that will not stop within it is left to postgres to notice its data dir is gone; no verdict reads it (#2216) (#<issue>)",
    "harness/merge_gate.py:VERDICT_POLL_S": "read by no verdict: how often a waiting call looks, the ETA it prints, the trees its median covers, an exit code (#2263)",
    "harness/merge_gate.py:GUESS_TREE_S": "read by no verdict: how often a waiting call looks, the ETA it prints, the trees its median covers, an exit code (#2263)",
    "harness/merge_gate.py:TIMES_KEPT": "read by no verdict: how often a waiting call looks, the ETA it prints, the trees its median covers, an exit code (#2263)",
    "harness/merge_gate.py:KILL_GRACE_S": "how long a step's group gets to end on SIGTERM before SIGKILL; it changes when cleanup finishes, not what is cleaned (#2569)",
    "harness/merge_gate.py:PG_START_SLACK_S": "clock slack when matching a pid to its postmaster.pid start time; a miss leaves a directory in place, never stops another process (#2569)",
}

NEVER_CUTS = {
    "harness/merge_gate.py:STEP_MARGIN": "only sizes the budget that merge_gate_step_timeout cuts at, and that cut is recorded there (#2606)",
    "harness/merge_gate.py:MAIN_WAIT_S": "only orders main's tip ahead of the pull requests once it is that old; no tree is cut or dropped by it (#2303)",
    "harness/merge_gate.py:AGE_CAP_S": "only orders pull requests that waited this long ahead of shorter ones; no tree is cut or dropped by it (#2614)",
}
