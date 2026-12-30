"""The benchmarks hold also holds the weekly canary and the holdout night sample, and nothing else. A1."""
from harness import hold


def test_canary_job_is_measurement():
    job = {"argv": ["python", "-m", "harness.cli", "canary", "--run"], "requested_by": "canary"}
    assert hold.measurement(job)


def test_holdout_sample_job_is_measurement():
    job = {"argv": ["python", "-m", "harness.cli", "holdout-sources", "--sample"], "requested_by": "holdout-sample"}
    assert hold.measurement(job)


def test_holdout_draft_job_is_measurement():
    job = {"argv": ["python", "-m", "harness.cli", "holdout-sources", "--draft-run", "src"],
           "requested_by": "holdout-sample"}
    assert hold.measurement(job)


def test_merge_gate_job_is_not_measurement():
    job = {"argv": ["soh", "merge-gate", "--first"], "requested_by": "merge-gate"}
    assert not hold.measurement(job)


def test_hand_run_holdout_is_not_measurement():
    job = {"argv": ["soh", "holdout-sources", "--sample"], "requested_by": "owner"}
    assert not hold.measurement(job)
