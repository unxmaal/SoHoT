"""The eval home's watchdog never gives back a model a sohot-<lane> alias routes to on its server; a lane that serves a pinned lane's model is answered by the serving-owned server (#2597)."""
from pathlib import Path

import pytest

from harness import gateway, interactive, lanes as lane_table, mlx_server, router
from harness import watchdog as wd, watchdog_hands, watchdog_observe
from tests.test_idle_unload_1157 import DAY, ORNITH, Served, _found

FIXTURE = Path(__file__).parent / "fixtures" / "drill_2595"
PINNED = {"code": {"stem": ORNITH}, "decide": {"stem": "imajev-4b-Q8_0"}, "extract": {"stem": "Qwen2.5-7B-Instruct-Q4_K_M"}}
MLX = "mlx-community/Qwen2.5-0.5B-Instruct-4bit"
NO_LANE = "Qwen3-4B-Instruct-2507-Q4_K_M"


@pytest.fixture(autouse=True)
def served_config(monkeypatch):
    monkeypatch.setenv(gateway.ENV_VAR, str(FIXTURE / "config.yaml"))
    monkeypatch.setattr(interactive, "pinned", lambda: PINNED)
    monkeypatch.delenv(interactive.URL_ENV, raising=False)
    monkeypatch.delenv(interactive.PORT_ENV, raising=False)


class Lanes(Served):
    def lane_held(self):
        return watchdog_observe.Probes.lane_held(self)

    def launchd_loaded(self, service):
        return True


def lanes(tmp_path, **kw):
    fake = Lanes(tmp_path, asked=DAY - 86400, extra=[
        {"server": "router", "model": NO_LANE, "in_flight": False},
        {"server": "mlx", "model": MLX, "in_flight": False}], **kw)
    fake._asked.update({NO_LANE: DAY - 86400, MLX: DAY - 86400})
    return fake


def _primed(tmp_path):
    watchdog_observe.observe(lanes(tmp_path), None, DAY - 2 * 86400)


def test_the_watchdog_skips_idle_unload_for_a_stem_a_lane_routes_to_on_the_eval_router(tmp_path):
    _primed(tmp_path)
    found, _ = _found(lanes(tmp_path), DAY)
    assert ORNITH not in [f.evidence["model"] for f in found]


def test_it_still_unloads_a_stem_no_lane_routes_to_the_mlx_models_among_them(tmp_path):
    _primed(tmp_path)
    found, _ = _found(lanes(tmp_path), DAY)
    assert sorted(f.evidence["model"] for f in found) == sorted([NO_LANE, MLX])


def test_a_stem_only_the_serving_owned_server_is_routed_to_is_not_held_here():
    assert "Qwen2.5-7B-Instruct-Q4_K_M" in gateway.lane_routed()
    assert "imajev-4b-Q8_0" in gateway.lane_routed()
    assert "imajev-4b-Q8_0" not in gateway.lane_routed(off=interactive.url())
    assert ORNITH in gateway.lane_routed(off=interactive.url())


def test_an_unreadable_lane_route_gives_nothing_back_and_says_why(tmp_path):
    class Unreadable(Lanes):
        def lane_held(self):
            raise OSError("no served config")
    world = watchdog_observe.observe(Unreadable(tmp_path, asked=DAY - 86400), None, DAY)
    assert world.lane_held is None and "lane_held" in world.gaps
    assert [f for f in wd.judge(world)[0] if f.criterion == "idle_unload"] == []


def test_a_gateway_that_is_loaded_with_no_lane_route_in_its_config_is_unreadable(tmp_path, monkeypatch):
    monkeypatch.setenv(gateway.ENV_VAR, str(tmp_path / "missing.yaml"))
    with pytest.raises(ValueError):
        watchdog_observe.Probes.lane_held(Lanes(tmp_path))
    assert watchdog_observe.Probes.lane_held(type("NoGateway", (Lanes,), {"launchd_loaded": lambda self, s: False})(tmp_path)) == set()


def test_the_unload_keeps_the_lane_routed_stem_and_gives_back_the_rest(shown_live, monkeypatch):
    asked = []
    monkeypatch.setattr(router, "release", lambda stems, why, **kw: asked.append((stems, kw["keep"])) or [])
    monkeypatch.setattr(mlx_server, "release", lambda model, why, **kw: asked.append((model, kw["keep"])) or True)
    ev = {"server": "router", "model": ORNITH, "idle_s": 700, "limit_s": 600.0, "day": True}
    for e in (ev, {**ev, "model": NO_LANE}, {**ev, "server": "mlx", "model": MLX}):
        watchdog_hands.Hands().do(wd.UNLOAD, wd.Finding("idle_unload", wd.Subject("model", f"{e['server']} {e['model']}", "t"), e))
    assert [(m, ORNITH in keep, NO_LANE in keep) for m, keep in asked] == [([ORNITH], True, False), ([NO_LANE], True, False), (MLX, True, False)]


def test_an_unreadable_served_config_at_unload_time_keeps_the_model(shown_live, monkeypatch):
    def boom(*a, **kw):
        raise OSError("gone")
    monkeypatch.setattr(gateway, "lane_routed", boom)
    monkeypatch.setattr(router, "release", lambda *a, **kw: pytest.fail("released"))
    ev = {"server": "router", "model": NO_LANE, "idle_s": 700, "limit_s": 600.0, "day": True}
    out = watchdog_hands.Hands().do(wd.UNLOAD, wd.Finding("idle_unload", wd.Subject("model", "router x", "t"), ev))
    assert "kept" in out and "could not be read" in out


def test_a_lane_that_follows_a_pinned_lane_is_answered_by_the_serving_owned_server(monkeypatch):
    monkeypatch.setattr(lane_table, "FOLLOWS", lane_table.load_follows())
    defaults = {lane: f"llamacpp:{ORNITH}" for lane in ("code", "web", "svg", "agent")}
    got = {e["model_name"]: e["litellm_params"]["api_base"]
           for e in gateway.served(FIXTURE / "config.yaml", defaults=defaults, nodes=[])["model_list"]
           if e["model_name"] in ("sohot-code", "sohot-web", "sohot-svg", "sohot-agent")}
    port = interactive.url().rsplit(":", 1)[1]
    assert got["sohot-code"] == got["sohot-web"] == got["sohot-svg"] == f"{interactive.url()}/v1"
    assert got["sohot-agent"] != got["sohot-code"] and port in got["sohot-code"]
