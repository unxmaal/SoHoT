"""A delegation behind a case it cannot cut (a video render) waits for the case boundary and is served. #2403."""

import pytest

from evals import run as R
from evals import watch
from evals.runners.base import BaseRunner
from evals.runners.process import ProcessRunner
from harness import delegate, serve_lease
from tests.test_admit_wait_2390 import pressed, yield_after_first_poll  # noqa: F401
from tests.test_mcp_delegate import fake  # noqa: F401
from tests.test_serving_lease_1556 import held  # noqa: F401
from tests.test_interleave_816 import CH, INC, _pair
from tests.test_pause_813 import _args, clock, quiet  # noqa: F401


def test_a_delegation_waits_out_a_case_that_cannot_be_cut_and_is_served_after_the_yield(fake, pressed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(delegate, "loaded", lambda where, **k: False)
    pressed.case("h3", "video-grid-0034", 182.0, cuttable=False)
    yield_after_first_poll(monkeypatch, pressed, "a code delegation")
    got = delegate.complete("code", "write add", delegated=True)
    assert got["text"] and got["serve_wait_s"] >= serve_lease.POLL_S and len(fake.seen) == 1
    assert pressed.cut_asked() is False


def test_a_case_that_can_be_cut_is_still_asked_to_cut(fake, pressed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(delegate, "loaded", lambda where, **k: False)
    pressed.case("q3", "c1", 182.0)
    yield_after_first_poll(monkeypatch, pressed, "a code delegation")
    delegate.complete("code", "write add", delegated=True)
    assert pressed.cut_asked() is True


def test_a_case_that_cannot_be_cut_and_never_ends_refuses_at_the_wait_limit_without_a_cut_ask(fake, pressed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(serve_lease, "CUT_WAIT_S", 0.05)
    monkeypatch.setattr(serve_lease, "WAIT_S", 0.4)
    monkeypatch.setattr(delegate, "loaded", lambda where, **k: False)
    pressed.case("h3", "video-grid-0034", 182.0, cuttable=False)
    with pytest.raises(delegate.Refused) as err:
        delegate.complete("code", "write add", delegated=True)
    assert "did not reach a case boundary in 0.4s" in str(err.value)
    assert pressed.cut_asked() is False and fake.seen == []


def test_with_no_eval_to_yield_a_delegation_is_refused_after_the_wait_limit(fake, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(serve_lease, "WAIT_S", 0.2)
    monkeypatch.setattr(serve_lease, "POLL_S", 0.01)
    monkeypatch.setattr(delegate, "held_now", lambda who="delegate": "eval for 1s (pid 1)")
    monkeypatch.setattr(delegate, "loaded", lambda where, **k: False)
    with pytest.raises(delegate.Refused, match="does not yield to serving"):
        delegate.complete("code", "write add", delegated=True)
    assert fake.seen == []


def test_a_process_engine_runner_is_not_cuttable_and_a_text_runner_is():
    assert ProcessRunner.cuttable is False and BaseRunner.cuttable is True


def test_the_eval_records_each_case_cuttable_as_its_runner_says(monkeypatch, tmp_path, quiet, clock, held):  # noqa: F811
    runners, _ = _pair(monkeypatch, clock)
    runners[INC].cuttable = False
    seen = {}
    case = serve_lease.Yielder.case

    def spy(self, candidate, name, planned_s, cuttable=True):
        seen.setdefault(candidate, set()).add(cuttable)
        return case(self, candidate, name, planned_s, cuttable)
    monkeypatch.setattr(serve_lease.Yielder, "case", spy)
    assert R._execute(_args(tmp_path / "run", candidates=f"{INC},{CH}", stop_at=clock.now + 59.0)) == watch.PAUSED
    assert seen == {runners[INC].candidate: {False}, runners[CH].candidate: {True}}
