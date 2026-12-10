"""A delegation behind a case that ignores its cut keeps waiting when the case's planned end is inside WAIT_S. #2407."""

import pytest

from harness import delegate, serve_lease
from tests.test_admit_wait_2390 import pressed, yield_after_first_poll  # noqa: F401
from tests.test_mcp_delegate import fake  # noqa: F401


def _old_record(eye, planned_s):
    eye.case("h3", "video-grid-0037", planned_s)
    eye.record.pop("cuttable")
    serve_lease._write(eye.path, eye.record)


def _tight(monkeypatch, wait_s):
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(serve_lease, "CUT_WAIT_S", 0.05)
    monkeypatch.setattr(serve_lease, "WAIT_S", wait_s)
    monkeypatch.setattr(serve_lease, "PLAN_SLACK_S", 0.0)
    monkeypatch.setattr(delegate, "loaded", lambda where, **k: False)


def test_an_old_record_with_its_planned_end_inside_the_wait_is_waited_for_and_served(fake, pressed, monkeypatch):  # noqa: F811
    _tight(monkeypatch, 2.0)
    _old_record(pressed, 0.5)
    yield_after_first_poll(monkeypatch, pressed, "a code delegation")
    got = delegate.complete("code", "write add", delegated=True)
    assert got["text"] and got["serve_wait_s"] >= serve_lease.POLL_S and len(fake.seen) == 1
    assert pressed.cut_asked() is True


def test_an_old_record_with_its_planned_end_beyond_the_wait_still_refuses_after_the_cut_wait(fake, pressed, monkeypatch):  # noqa: F811
    _tight(monkeypatch, 0.5)
    _old_record(pressed, 600.0)
    with pytest.raises(delegate.Refused, match="did not within 0.05s"):
        delegate.complete("code", "write add", delegated=True)
    assert fake.seen == []


def test_a_case_that_ignores_the_cut_and_outlasts_its_plan_refuses_at_the_wait_limit(fake, pressed, monkeypatch):  # noqa: F811
    _tight(monkeypatch, 0.5)
    _old_record(pressed, 0.3)
    with pytest.raises(delegate.Refused, match="ignored a cut and did not end in 0.5s"):
        delegate.complete("code", "write add", delegated=True)
    assert fake.seen == []


def test_a_case_without_a_planned_end_refuses_after_the_cut_wait(fake, pressed, monkeypatch):  # noqa: F811
    _tight(monkeypatch, 2.0)
    _old_record(pressed, None)
    with pytest.raises(delegate.Refused, match="did not within 0.05s"):
        delegate.complete("code", "write add", delegated=True)


def test_plan_left_is_the_time_to_the_planned_end_and_names_no_plan_as_none():
    now = 1000.0
    rec = {"state": serve_lease.CASE, "case_started": 900.0, "planned_s": 183.0}
    assert serve_lease.plan_left([rec], now) == pytest.approx(83.0)
    assert serve_lease.plan_left([{"state": serve_lease.CASE}], now) is None
    assert serve_lease.plan_left([{"state": serve_lease.YIELDED}], now) is None


def test_a_planned_end_whose_slack_reaches_past_the_wait_refuses_after_the_cut_wait(fake, pressed, monkeypatch):  # noqa: F811
    _tight(monkeypatch, 0.5)
    monkeypatch.setattr(serve_lease, "PLAN_SLACK_S", 1.0)
    _old_record(pressed, 0.3)
    with pytest.raises(delegate.Refused, match="did not within 0.05s"):
        delegate.complete("code", "write add", delegated=True)
