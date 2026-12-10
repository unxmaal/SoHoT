"""A method case's inner calls stream, so a delegation's cut ask ends the call in flight; a case past its plan is waited out. #2413."""
import json
import time

import pytest

from evals.core import Case
from evals.runners.base import RunnerError
from evals.runners.method import PlanRunner, TemplateRunner
from evals.runners.repair import RepairRunner
from evals.runners.text import CompletionRunner
from harness import completion, delegate, methods, serve_lease
from tests.test_admit_wait_2390 import pressed, yield_after_first_poll  # noqa: F401
from tests.test_mcp_delegate import fake  # noqa: F401

GW = "http://gw"


def _lines(text="ok"):
    yield "data: " + json.dumps({"choices": [{"delta": {"content": text}}]}) + "\n"
    yield "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}],
                                 "usage": {"completion_tokens": 1}})
    yield "data: [DONE]"


@pytest.fixture
def wire(monkeypatch):
    """The gateway's wire: what each request asked, a streamed one answered through the real SSE assembly."""
    sent = []

    def send(gateway, payload, timeout):
        sent.append(bool(payload.get("stream")))
        body, timing = completion.assemble(_lines(), time.perf_counter(), timeout)
        return completion.Streamed(body, timing)
    monkeypatch.setattr(completion, "_send", send)
    return sent


def _case():
    return Case(id="c", modality="extract", prompt="Q?", assertions={"equals": "ok"})


def _template(steps=2):
    reads = "".join("{d%d}" % i for i in range(steps))
    return methods.from_template({"name": "x", "kind": "multi-call", "steps": [
        *({"as": f"d{i}", "prompt": "{task}"} for i in range(steps)), {"prompt": "{task} " + reads}]})


def test_a_plan_call_is_streamed_and_cut_at_its_first_chunk(wire):
    runner = PlanRunner(CompletionRunner(GW, "q"))
    with completion.cutting(lambda: True), pytest.raises(RunnerError):
        runner.generate(_case())
    assert wire == [True]


def test_a_template_step_is_streamed_and_cut_at_its_first_chunk(wire):
    runner = TemplateRunner(CompletionRunner(GW, "q"), _template())
    with completion.cutting(lambda: True), pytest.raises(RunnerError):
        runner.generate(_case())
    assert wire == [True]


def test_a_template_case_asked_to_cut_between_two_steps_never_starts_the_next_call(wire):
    runner = TemplateRunner(CompletionRunner(GW, "q"), _template(steps=3))
    with completion.cutting(lambda: len(wire) >= 2), pytest.raises(RunnerError):
        runner.generate(_case())
    assert wire == [True, True]


def test_a_repair_attempt_is_streamed_and_cut_at_its_first_chunk(wire):
    runner = RepairRunner(GW, "q", attempts=2)
    with completion.cutting(lambda: True), pytest.raises(RunnerError):
        runner.generate(_case())
    assert wire == [True]


def _past_plan(eye, ran_s, planned_s):
    eye.case("t-evoteam", "code-synth-2107", planned_s)
    eye.record["case_started"] = time.time() - ran_s
    serve_lease._write(eye.path, eye.record)


def _tight(monkeypatch, wait_s):
    monkeypatch.setattr(serve_lease, "CUT_AFTER_S", 0.0)
    monkeypatch.setattr(serve_lease, "CUT_WAIT_S", 0.05)
    monkeypatch.setattr(serve_lease, "WAIT_S", wait_s)
    monkeypatch.setattr(serve_lease, "PLAN_SLACK_S", 0.0)
    monkeypatch.setattr(delegate, "loaded", lambda where, **k: False)


def test_a_case_past_its_planned_end_that_has_not_cut_is_waited_out_and_served(fake, pressed, monkeypatch):  # noqa: F811
    _tight(monkeypatch, 2.0)
    _past_plan(pressed, 151.0, 135.0)
    yield_after_first_poll(monkeypatch, pressed, "a web delegation")
    got = delegate.complete("code", "write add", delegated=True)
    assert got["text"] and got["serve_wait_s"] >= serve_lease.POLL_S and len(fake.seen) == 1


def test_a_case_past_its_plan_that_never_ends_refuses_at_the_wait_limit_not_the_cut_wait(fake, pressed, monkeypatch):  # noqa: F811
    _tight(monkeypatch, 0.5)
    _past_plan(pressed, 151.0, 135.0)
    started = time.monotonic()
    with pytest.raises(delegate.Refused, match="ignored a cut and did not end in 0.5s"):
        delegate.complete("code", "write add", delegated=True)
    assert time.monotonic() - started >= 0.45 and fake.seen == []
