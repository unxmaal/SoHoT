"""The svg tool takes the serve lease and cuts a running eval case as the text lanes do; a failed tool call and a spec say what is true. #2401."""
import subprocess
import threading
from types import SimpleNamespace

import pytest

from harness import adopt, delegate, models, purpose, serve_lease, winners
from harness.commands import lanes
from tests.test_admit_wait_2390 import _yield_when_cut, pressed  # noqa: F401
from tests.test_mcp_delegate import fake  # noqa: F401

ARGS = SimpleNamespace(model=None, gateway=None)
mcp_server = pytest.importorskip("harness.mcp_server")


@pytest.mark.gauntlet("a-guard-built-and-tested-that-nothing-invokes", site="harness/commands/lanes.py:_complete")
@pytest.mark.parametrize("tag", [purpose.WORK, purpose.SMOKE])
def test_an_svg_call_under_a_held_eval_cuts_the_case_and_answers_for_a_client_and_the_probe(fake, pressed, monkeypatch, tag):  # noqa: F811
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(delegate, "loaded", lambda where, **k: False)
    t = _yield_when_cut(pressed)
    with purpose.using(tag):
        _, raw, _ = lanes._complete(ARGS, "svg", "A red circle on a white square.")
    t.join(5)
    assert raw and len(fake.seen) == 1
    assert [(h["lane"], h["state"]) for h in serve_lease.holders()] == [("svg", "idle")]


@pytest.mark.gauntlet("a-guard-built-and-tested-that-nothing-invokes", site="harness/commands/lanes.py:_complete")
@pytest.mark.parametrize("tag", [purpose.WORK, purpose.SMOKE])
def test_an_svg_call_that_the_case_will_not_yield_to_is_refused_not_left_to_the_probe_limit(fake, pressed, monkeypatch, tag):  # noqa: F811
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(serve_lease, "WAIT_S", 0.2)
    with purpose.using(tag), pytest.raises(delegate.Refused):
        lanes._complete(ARGS, "svg", "A red circle on a white square.")
    assert pressed.cut_asked() is True and fake.seen == []


def test_an_svg_call_with_nothing_held_goes_straight_and_takes_no_lease(fake, monkeypatch):  # noqa: F811
    monkeypatch.setattr(delegate, "held_now", lambda who="delegate": "")
    with purpose.using(purpose.SMOKE):
        _, raw, _ = lanes._complete(ARGS, "svg", "A red circle on a white square.")
    assert raw and serve_lease.holders() == []


def _lh(stderr="", stdout="", rc=1):
    return SimpleNamespace(stderr=stderr, stdout=stdout, returncode=rc)


WARN = "warning: q3-30b is a deprecated alias for mlx-community/Qwen3-30B-A3B-Instruct-2507-4bit; use it\n"


@pytest.mark.gauntlet("an-error-swallowed", site="harness/mcp_server.py:_failure")
def test_a_timed_out_tool_call_reports_the_timeout_though_stderr_holds_only_warnings(monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired(a[0], 5, stderr=(WARN * 2).encode())
    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(mcp_server.ToolError, match="timed out after 5s") as err:
        mcp_server.run_lh([*mcp_server.LH, "svg", "x"], timeout=5)
    assert "deprecated" not in str(err.value)


@pytest.mark.gauntlet("an-error-swallowed", site="harness/mcp_server.py:_failure")
def test_a_failed_call_names_what_failed_past_the_warnings_that_came_first(monkeypatch):
    said = WARN * 2 + "svg timed out after 180s waiting for the model\n"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _lh(stderr=said))
    with pytest.raises(mcp_server.ToolError) as err:
        mcp_server.run_lh([*mcp_server.LH, "svg", "x"])
    assert str(err.value) == "svg timed out after 180s waiting for the model"


@pytest.mark.gauntlet("an-error-swallowed", site="harness/mcp_server.py:_failure")
def test_a_failed_call_with_only_warnings_says_it_exited_rather_than_quoting_them(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _lh(stderr=WARN * 2, rc=-15))
    with pytest.raises(mcp_server.ToolError) as err:
        mcp_server.run_lh([*mcp_server.LH, "svg", "x"])
    assert "deprecated" not in str(err.value) and "exited -15" in str(err.value)


@pytest.mark.gauntlet("identity-by-name-not-by-content", site="harness/models.py:current")
@pytest.mark.parametrize("adopted", ["plan:q3-30b", "best-of:3:q3-30b", "q3-30b"])
def test_an_adopted_spec_on_a_deprecated_nickname_is_served_by_the_real_id_without_a_warning(monkeypatch, capsys, adopted):
    monkeypatch.setattr(adopt, "serving_default", lambda lane, typed="": adopted)
    got = delegate.lane_model("svg")
    real = models.deprecated()["q3-30b"]
    assert got == adopted.replace("q3-30b", real) and models.deprecation(got) == ""
    assert "deprecated" not in capsys.readouterr().err


def test_a_model_chosen_by_hand_on_a_nickname_still_warns(capsys):
    assert delegate.lane_model("svg", "q3-30b") == "q3-30b"
    assert "deprecated alias" in capsys.readouterr().err


def test_no_shipped_default_resolves_through_a_deprecated_alias():
    named = {lane: spec for lane, spec in winners.typed().items() if models.deprecation(spec)}
    assert named == {}
