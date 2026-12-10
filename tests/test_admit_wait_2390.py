"""A client call with the model resident under a held machine at raised memory pressure waits for the eval. #2390."""
import threading
import time

import pytest

from harness import delegate, exclusive, pressure, purpose, serve_lease
from tests.test_mcp_delegate import fake  # noqa: F401


@pytest.fixture
def pressed(monkeypatch, tmp_path):
    """An eval of this process in a case, the lane's model resident, memory pressure at level 2."""
    eye = serve_lease.Yielder(tmp_path / "run")
    eye.case("cand", "c1", 600.0)
    monkeypatch.setattr(delegate, "held_now", lambda who="delegate": "eval for 1s (pid 1)")
    monkeypatch.setattr(delegate, "loaded", lambda where, **k: True)
    monkeypatch.setattr(exclusive, "holder", lambda: {})
    monkeypatch.setattr(pressure, "sample", lambda *a, **k: pressure.Pressure(level=2))
    monkeypatch.setattr(serve_lease, "POLL_S", 0.01)
    yield eye
    eye.close()


def yield_after_first_poll(monkeypatch, eye, to):
    """The eval yields once the waiting call has polled and seen it in its case, so the yield cannot come before the wait."""
    seen = []
    real = serve_lease.yielders

    def yielders(*a, **k):
        if seen:
            eye.yielding(to)
        seen.append(1)
        return real(*a, **k)
    monkeypatch.setattr(serve_lease, "yielders", yielders)


@pytest.mark.parametrize("tag", [purpose.WORK, purpose.SMOKE])
def test_a_resident_model_at_raised_pressure_waits_for_the_eval_to_yield_and_answers(fake, pressed, monkeypatch, tag):  # noqa: F811
    yield_after_first_poll(monkeypatch, pressed, "a repo delegation")
    got = delegate.complete("code", "write add", delegated=True, tag=tag)
    assert got["text"] and got["serve_wait_s"] >= serve_lease.POLL_S and len(fake.seen) == 1


@pytest.mark.parametrize("tag", [purpose.WORK, purpose.SMOKE])
def test_an_eval_that_never_yields_refuses_after_the_wait_limit_naming_the_holder(fake, pressed, monkeypatch, tag):  # noqa: F811
    monkeypatch.setattr(serve_lease, "WAIT_S", 0.3)
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 99.0)
    started = time.monotonic()
    with pytest.raises(delegate.Refused) as err:
        delegate.complete("code", "write add", delegated=True, tag=tag)
    assert "eval for 1s (pid 1)" in str(err.value) and time.monotonic() - started >= 0.3
    assert fake.seen == [] and serve_lease.holders() == []


def _yield_when_cut(eye):
    """A case that goes between cases once a delegation has asked it to cut, as the run's own watch does."""
    def run():
        for _ in range(500):
            if eye.cut_asked():
                eye.cut_done()
                eye.yielding("a delegation")
                return
            time.sleep(0.01)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


@pytest.mark.parametrize("tag", [purpose.WORK, purpose.SMOKE])
def test_a_local_complete_cuts_the_case_and_answers_for_a_client_and_for_the_probe(fake, pressed, monkeypatch, tag):  # noqa: F811
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(delegate, "loaded", lambda where, **k: False)
    t = _yield_when_cut(pressed)
    got = delegate.complete("code", "write add", delegated=True, tag=tag)
    t.join(5)
    assert got["text"] and len(fake.seen) == 1


@pytest.mark.parametrize("tag", [purpose.WORK, purpose.SMOKE])
def test_an_agent_call_cuts_the_case_and_gets_its_turn_for_a_client_and_for_the_probe(fake, pressed, monkeypatch, tag):  # noqa: F811
    mcp_server = pytest.importorskip("harness.mcp_server")
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(delegate, "loaded", lambda where, **k: False)
    _, where = delegate.route("code")
    t = _yield_when_cut(pressed)
    with purpose.using(tag), mcp_server._agent_serving(where, 10) as turn:
        assert turn["holder"] and turn["cut"] is True
    t.join(5)


def test_the_probe_with_nothing_held_goes_straight_and_takes_no_lease(fake, pressed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(delegate, "held_now", lambda who="delegate": "")
    got = delegate.complete("code", "write add", delegated=True, tag=purpose.SMOKE)
    assert got["text"] and serve_lease.holders() == [] and pressed.cut_asked() is False


def test_the_probe_beside_a_resident_model_answers_at_once_without_cutting(fake, pressed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pressure, "sample", lambda *a, **k: pressure.Pressure(level=0))
    got = delegate.complete("code", "write add", delegated=True, tag=purpose.SMOKE)
    assert got["text"] and pressed.cut_asked() is False


@pytest.mark.parametrize("tag", [purpose.WORK, purpose.SMOKE])
def test_both_ask_the_case_to_cut_where_it_does_not_yield(fake, pressed, monkeypatch, tag):  # noqa: F811
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(serve_lease, "WAIT_S", 0.2)
    with pytest.raises(delegate.Refused):
        delegate.complete("code", "write add", delegated=True, tag=tag)
    assert pressed.cut_asked() is True
