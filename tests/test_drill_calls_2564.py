"""The hostile drill's calls ask a hybrid thinking lane the way a client and the lane probe do (#2564)."""
import pytest

from harness import completion, drill, drill_live, drill_verdict as dv, gateway, lane_probe, serving_accept as sa
from tests.test_hostile_drill_2322 import World, make, rec_of

reasons = completion.reasons


def _routes(*lanes):
    return {lane: f"M-{lane}" for lane in lanes}, {lane: f"M-{lane}" for lane in lanes}


def test_a_lane_that_spends_a_thinking_on_reply_on_reasoning_answers_the_client_call():
    routes, loaded = _routes("code", "decide")
    with sa.fake_gateway(routes, loaded) as url:
        got = {lane: drill_live.client_call(lane, url) for lane in routes}
    assert all(g["ok"] for g in got.values()), got


def test_a_lane_that_is_down_still_fails_the_client_call():
    routes, loaded = _routes("code", "decide")
    with sa.fake_gateway(routes, loaded, down=("decide",)) as url:
        up, down = drill_live.client_call("code", url), drill_live.client_call("decide", url)
    assert up["ok"] and not down["ok"] and "timed out" in down["reason"]


def test_the_stub_lane_does_return_only_reasoning_when_asked_with_thinking_on():
    routes, loaded = _routes("code")
    with sa.fake_gateway(routes, loaded) as url:
        with pytest.raises(completion.CompletionError) as err:
            completion.complete("hi", gateway.LANE_ALIAS.format("code"), url, max_tokens=drill.ANSWER_TOKENS)
    assert err.value.failure_class == reasons.TOKEN_BUDGET_EXHAUSTED


def test_the_client_call_sends_the_probes_template_and_the_drills_budget(monkeypatch):
    sent = {}
    monkeypatch.setattr(completion, "complete", lambda prompt, model, url, **kw: sent.update(kw) or "OK")
    assert drill_live.client_call("code", "http://gw")["ok"]
    assert sent["template"] == lane_probe.request("code", "m")["chat_template_kwargs"] == {"enable_thinking": False}
    assert sent["max_tokens"] == drill.ANSWER_TOKENS


def test_the_simulation_passes_the_clients_criterion_against_a_thinking_lane(tmp_path):
    got, rec = sa.simulate(tmp_path)
    assert got["overall"] == dv.PASS and "clients" not in sa.failed(got)
    assert all(c["ok"] for c in rec["client_calls"])


def test_the_simulation_still_fails_the_clients_criterion_for_a_down_lane(tmp_path):
    got, _ = sa.simulate(tmp_path / "b", "clients")
    assert "clients" in sa.failed(got)


def _reply(monkeypatch, exc):
    def fake(*a, **k):
        if exc:
            raise exc
        return "OK"
    monkeypatch.setattr(completion, "complete", fake)


def test_a_flood_reply_that_spent_its_tokens_on_reasoning_counts_as_answered(monkeypatch):
    _reply(monkeypatch, completion.CompletionError("no answer", reasons.TOKEN_BUDGET_EXHAUSTED))
    assert drill_live.flood_one("stem") is True


@pytest.mark.parametrize("exc", [completion.CompletionError("timed out", reasons.TIMEOUT), ConnectionError("refused"),
                                 completion.CompletionError("empty completion", reasons.CONTENT_FAILED)])
def test_a_flood_request_the_server_did_not_answer_is_not_counted(monkeypatch, exc):
    _reply(monkeypatch, exc)
    with pytest.raises(type(exc)):
        drill_live.flood_one("stem")


def test_the_flood_sends_the_same_request_as_before(monkeypatch):
    sent = {}
    monkeypatch.setattr(completion, "complete", lambda prompt, model, url, **kw: sent.update(kw, prompt=prompt) or "OK")
    drill_live.flood_one("stem")
    assert sent["max_tokens"] == drill.ANSWER_TOKENS and "template" not in sent and sent["prompt"] == drill.FLOOD_PROMPT


def test_a_flood_nothing_answered_records_why_the_first_was_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(drill, "FLOOD_WORKERS", 1)
    monkeypatch.setattr(drill, "FLOOD_MAX", 3)
    w = World(warn_at=30.0)

    def refuse(stem):
        raise completion.CompletionError("llamacpp:big timed out after 60s", reasons.TIMEOUT)
    d = make(tmp_path, w, flood_one=refuse)
    d.run()
    fl = rec_of(d)["stages"]["flood"]
    assert fl["sent"] == 3 and fl["answered"] == 0 and "timed out after 60s" in fl["first_unanswered"]
    assert "first refusal: CompletionError" in "\n".join(drill.summary(rec_of(d)))
