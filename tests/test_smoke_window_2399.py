"""Smoke during a discover measure window: a released stem is expected, the slot probe asks only what the gateway serves, an engine timeout under a measured job warns. #2399."""
from __future__ import annotations

import httpx
import pytest

from harness import engine_smoke, exclusive, interactive, slot_probe, workqueue
from tests.test_window_restore_2093 import CODE, DECIDE, Clock, LaggingRouter, _open, planted  # noqa: F401


def test_a_stem_an_open_window_released_is_expected_not_missing(planted):  # noqa: F811
    clock, said = Clock(), []
    server = LaggingRouter(clock)
    with _open(server, clock, said):
        got = interactive.health(get=server.get)
        assert got["missing"] == [] and got["released"] == [CODE, DECIDE]


def test_a_stem_the_window_kept_that_is_gone_still_fails(planted):  # noqa: F811
    clock, said = Clock(), []
    server = LaggingRouter(clock)
    with screen_open_keeping(server, clock, said, CODE):
        server.status[CODE] = "unloaded"
        got = interactive.health(get=server.get)
        assert got["missing"] == [CODE] and got["released"] == [DECIDE]


def screen_open_keeping(server, clock, said, stem):
    from harness import screen_window
    return screen_window.opened(900.0, "a screen window", keep=[stem], get=server.get, post=server.post,
                                sleep=clock.sleep, clock=clock, say=said.append)


def test_a_stem_missing_with_no_window_open_fails(planted):  # noqa: F811
    server = LaggingRouter(Clock())
    server.status[DECIDE] = "unloaded"
    got = interactive.health(get=server.get)
    assert got["missing"] == [DECIDE] and got["released"] == []


MODELS = [{"id": "gateway-model", "status": {"value": "loaded"}}, {"id": "eval-only", "status": {"value": "loaded"}}]


def test_the_slot_probe_skips_a_loaded_model_the_gateway_does_not_serve():
    assert slot_probe.pick(MODELS, served={"gateway-model"}) == "gateway-model"
    assert slot_probe.pick(MODELS[1:], served={"gateway-model"}) == ""
    assert slot_probe.pick(MODELS[1:], served=None) == "eval-only"


def test_the_gateway_model_list_is_what_the_probe_filters_by(monkeypatch):
    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"id": "a"}, {"id": "b"}]}
    monkeypatch.setattr(slot_probe.httpx, "get", lambda *a, **k: R())
    assert slot_probe.served_by("http://g") == {"a", "b"}

    def down(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(slot_probe.httpx, "get", down)
    assert slot_probe.served_by("http://g") is None


CONFIG = {"model_list": [{"model_name": "gguf", "litellm_params": {"model": "openai/gguf", "api_base": "http://127.0.0.1:8083/v1"}}]}


def _timeout(*a):
    raise httpx.ReadTimeout("timed out")


def _only_engine(monkeypatch):
    monkeypatch.setattr(engine_smoke, "picks", lambda data: {"llamacpp": "gguf"})


def test_an_engine_timeout_under_a_measured_job_warns_and_names_the_holder(monkeypatch):
    _only_engine(monkeypatch)
    rows = engine_smoke.smoke("http://g", "k", CONFIG, 1.0, ask=_timeout, holder=lambda: "job 5471 (discover measure)")
    assert [ok for ok, _ in rows] == [None] and "job 5471 (discover measure)" in rows[0][1]


def test_an_engine_timeout_with_nothing_measuring_still_fails(monkeypatch):
    _only_engine(monkeypatch)
    rows = engine_smoke.smoke("http://g", "k", CONFIG, 1.0, ask=_timeout, holder=lambda: "")
    assert [ok for ok, _ in rows] == [False]


def test_an_engine_that_refuses_under_a_measured_job_still_fails(monkeypatch):
    _only_engine(monkeypatch)

    def refuse(*a):
        raise ConnectionError("refused")
    rows = engine_smoke.smoke("http://g", "k", CONFIG, 1.0, ask=refuse, holder=lambda: "job 1 (x)")
    assert [ok for ok, _ in rows] == [False]


def test_main_exits_zero_on_a_warning_and_one_on_a_failure(monkeypatch, capsys):
    from harness import gateway_key
    monkeypatch.setattr(gateway_key, "key", lambda: "k")
    monkeypatch.setattr(engine_smoke, "load", lambda: CONFIG)
    monkeypatch.setattr(engine_smoke, "smoke", lambda *a, **k: [(True, "a"), (None, "b")])
    assert engine_smoke.main(["--gateway", "http://g"]) == 0 and "WARN  b" in capsys.readouterr().out
    monkeypatch.setattr(engine_smoke, "smoke", lambda *a, **k: [(None, "b"), (False, "c")])
    assert engine_smoke.main(["--gateway", "http://g"]) == 1


@pytest.mark.parametrize("argv,running,measured", [(["uv", "run", "soh", "discover", "--measure"], True, True),
                                                   (["uv", "run", "soh", "image"], True, False),
                                                   (["evals.run"], False, False)])
def test_measured_holder_names_only_a_running_measurement_holding_the_lock(monkeypatch, argv, running, measured):
    job = {"id": 5471, "title": "discover measure", "argv": argv, "state": workqueue.RUNNING if running else "done"}
    monkeypatch.setattr(exclusive, "machine_holder", lambda: {"job": "5471"})
    monkeypatch.setattr(workqueue, "get", lambda job_id, conn=None: job)
    assert bool(engine_smoke.measured_holder()) is measured
    if measured:
        assert "5471" in engine_smoke.measured_holder()
