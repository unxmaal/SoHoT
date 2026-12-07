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


@pytest.mark.parametrize("tag", [purpose.WORK, purpose.SMOKE])
def test_a_resident_model_at_raised_pressure_waits_for_the_eval_to_yield_and_answers(fake, pressed, tag):  # noqa: F811
    threading.Timer(0.1, pressed.yielding, ["a repo delegation"]).start()
    got = delegate.complete("code", "write add", delegated=True, tag=tag)
    assert got["text"] and got["serve_wait_s"] > 0 and len(fake.seen) == 1


@pytest.mark.parametrize("tag", [purpose.WORK, purpose.SMOKE])
def test_an_eval_that_never_yields_refuses_after_the_wait_limit_naming_the_holder(fake, pressed, monkeypatch, tag):  # noqa: F811
    monkeypatch.setattr(serve_lease, "WAIT_S", 0.3)
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 99.0)
    started = time.monotonic()
    with pytest.raises(delegate.Refused) as err:
        delegate.complete("code", "write add", delegated=True, tag=tag)
    assert "eval for 1s (pid 1)" in str(err.value) and time.monotonic() - started >= 0.3
    assert fake.seen == [] and serve_lease.holders() == []


def test_the_probe_waits_without_asking_the_case_to_cut_where_a_client_does(fake, pressed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(serve_lease, "WAIT_S", 0.2)
    for tag, asked in ((purpose.SMOKE, False), (purpose.WORK, True)):
        with pytest.raises(delegate.Refused):
            delegate.complete("code", "write add", delegated=True, tag=tag)
        assert pressed.cut_asked() is asked
