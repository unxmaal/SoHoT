"""A serving home is not a scratch home, and a lane whose model the interactive server holds is answered there from both homes. #2552, #2322."""
from __future__ import annotations

import json

import pytest

from harness import delegate, interactive, lanes, paths, router, serving
from tests.test_scratch_home_serving_1711 import ORNITH, URL, _plan
from tests.test_serving_shared_2418 import SHARED, homes  # noqa: F401  (the fixture)

SERVED = ("agent", *delegate.LANES)


@pytest.fixture
def split(homes, monkeypatch):  # noqa: F811
    eval_home, serving_home = homes
    (eval_home / interactive.PLAN_NAME).write_text(json.dumps(_plan()), encoding="utf-8")
    monkeypatch.delenv(interactive.KEY_ENV, raising=False)
    monkeypatch.setenv(paths.SHARED_ENV, SHARED)
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    monkeypatch.setenv(paths.ENV_VAR, str(serving_home))
    monkeypatch.delenv(paths.MACHINE_ENV, raising=False)
    monkeypatch.setattr(delegate, "_NOTED", set())
    monkeypatch.setattr(delegate, "lane_model", lambda lane, chosen=None: f"llamacpp:{ORNITH}")
    monkeypatch.setattr(lanes, "PERCEPTUAL", ())
    monkeypatch.setattr(router, "statuses", lambda get=None, base="": {ORNITH: "loaded"} if serving.bare(base) == URL else {})
    return eval_home, serving_home


def _routes(home):
    with paths.seated(home):
        return {lane: (spec, where.base, where.model) for lane in SERVED for spec, where in [delegate.route(lane)]}


def test_the_serving_home_beside_its_eval_home_is_not_a_scratch_home(split):
    assert paths.unbound_scratch() is False


def test_a_hand_set_home_with_no_eval_home_beside_it_is_still_a_scratch_home(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.ENV_VAR, str(tmp_path / "scratch"))
    for name in (paths.MACHINE_ENV, paths.EVAL_HOME_ENV, paths.SHARED_ENV):
        monkeypatch.delenv(name, raising=False)
    assert paths.unbound_scratch() is True


def test_the_scratch_note_is_not_printed_from_a_serving_home(split, capsys):
    delegate.route("agent")
    assert "binds no machine home" not in capsys.readouterr().err


def test_every_served_lane_resolves_to_the_same_spec_and_server_from_both_homes(split):
    eval_home, serving_home = split
    assert _routes(serving_home) == _routes(eval_home)


def test_the_agent_lane_is_answered_by_the_interactive_server_that_holds_its_model_not_the_eval_router(split):
    eval_home, serving_home = split
    for home in (eval_home, serving_home):
        spec, base, model = _routes(home)["agent"]
        assert (spec, base, model) == (f"llamacpp:{ORNITH}", URL, ORNITH)
        assert base != serving.LLAMACPP_URL


def test_a_lane_whose_model_the_interactive_server_does_not_hold_stays_on_the_eval_router(split, monkeypatch):
    monkeypatch.setattr(router, "statuses", lambda get=None, base="": {})
    for home in split:
        assert _routes(home)["agent"][1] == serving.LLAMACPP_URL


def test_a_lane_with_a_model_no_pinned_lane_serves_stays_on_the_eval_router(split, monkeypatch):
    monkeypatch.setattr(delegate, "lane_model", lambda lane, chosen=None: "llamacpp:Other-7B-Q4_K_M")
    for home in split:
        assert _routes(home)["agent"][1] == serving.LLAMACPP_URL


def test_a_screen_window_that_releases_the_pinned_set_does_not_send_the_agent_lane_anywhere_new(split, monkeypatch):
    monkeypatch.setattr(interactive, "windowed", lambda now=None: True)
    for home in split:
        assert _routes(home)["agent"][1] == serving.LLAMACPP_URL
