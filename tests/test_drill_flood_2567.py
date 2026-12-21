"""The hostile drill's flood reaches the model the drill loaded on the server that holds it, and a flood nothing answered fails the drill (#2567)."""
import pytest

from harness import completion, drill, drill_live, drill_verdict as dv, purpose, router, serving_accept as sa
from tests.test_hostile_drill_2322 import World, make, rec_of


@pytest.fixture(autouse=True)
def _routes():
    drill_live._ROUTES.clear()
    yield
    drill_live._ROUTES.clear()


def test_the_flood_asks_the_server_that_holds_the_model_for_the_name_an_eval_uses(monkeypatch):
    sent = []
    monkeypatch.setattr(router, "upstream_for", lambda spec, gateway="", route=None: ("http://eval-router:8081", spec.split(":", 1)[1]))
    monkeypatch.setattr(completion, "complete",
                        lambda prompt, model, base, **kw: sent.append((model, base, purpose.current(), kw["max_tokens"])) or "OK")
    assert drill_live.flood_one("Qwen-Big") is True
    assert sent == [("Qwen-Big", "http://eval-router:8081", purpose.EVAL, drill.ANSWER_TOKENS)]


def test_a_model_no_server_is_known_to_hold_is_a_refusal_not_an_answer(monkeypatch):
    monkeypatch.setattr(router, "upstream_for", lambda spec, gateway="", route=None: ("", ""))
    with pytest.raises(LookupError):
        drill_live.flood_one("ghost")


def test_the_simulation_floods_a_router_that_refuses_an_unknown_name(tmp_path):
    got, rec = sa.simulate(tmp_path)
    fl = rec["stages"]["flood"]
    assert got["overall"] == dv.PASS and fl["answered"] == fl["sent"] > 0 and fl["status"] == "done"


def test_a_flood_asking_for_a_name_the_router_does_not_know_fails_the_flood_criterion(tmp_path):
    got, rec = sa.simulate(tmp_path, "flood")
    fl = rec["stages"]["flood"]
    assert fl["answered"] == 0 and fl["status"] == "failed" and "not found" in fl["first_unanswered"]
    assert "flood" in sa.failed(got)


def _verdict(flood):
    rec = {"id": "x", "stages": {} if flood is None else {"flood": flood}}
    return dv._flood(rec, None, 0.0, 1.0)


def test_a_flood_nothing_answered_fails_the_verdict():
    got = _verdict({"sent": 300, "answered": 0, "status": "failed", "first_unanswered": "ProxyModelNotFoundError"})
    assert not got["ok"] and "none of 300" in got["evidence"] and "ProxyModelNotFoundError" in got["evidence"]


def test_a_skipped_or_missing_flood_fails_the_verdict():
    assert not _verdict({"status": "skipped", "why": "no model is loaded"})["ok"]
    assert not _verdict(None)["ok"]


def test_a_flood_that_was_answered_passes_the_verdict():
    got = _verdict({"sent": 300, "answered": 280, "status": "done", "stem": "mid"})
    assert got["ok"] and "280 of 300" in got["evidence"]


def test_the_stage_is_failed_in_the_record_when_nothing_answered(tmp_path, monkeypatch):
    monkeypatch.setattr(drill, "FLOOD_WORKERS", 1)
    monkeypatch.setattr(drill, "FLOOD_MAX", 3)
    w = World(warn_at=30.0)

    def refuse(stem):
        raise completion.CompletionError("model 'x' not found", completion.reasons.CONTENT_FAILED)
    d = make(tmp_path, w, flood_one=refuse)
    d.run()
    fl = rec_of(d)["stages"]["flood"]
    assert fl["status"] == "failed" and fl["answered"] == 0 and "none of 3" in fl["why"] and "not found" in fl["why"]


def test_the_abort_checks_keep_running_while_the_flood_sends(tmp_path, monkeypatch):
    import time
    monkeypatch.setattr(drill, "FLOOD_MAX", 10_000)
    monkeypatch.setattr(drill, "FLOOD_WORKERS", 2)
    w = World(free=48.0, critical_at=60.0)

    def flood(stem):
        w.floods.append(stem)
        w.outside = 100.0
        time.sleep(0.01)
        return True
    d = make(tmp_path, w, flood_one=flood)
    d.run()
    rec = rec_of(d)
    assert rec["outcome"] == "aborted-for-safety" and 0 < rec["stages"]["flood"]["sent"] < 10_000
