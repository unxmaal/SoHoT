"""The drill's served set is what serving routes to, not every stem the gateway names: an eval-home mlx candidate idle-unloaded is not a served model lost. #2595."""
from pathlib import Path

import pytest

from harness import drill_live, drill_verdict as dv, gateway, interactive

FIXTURE = Path(__file__).parent / "fixtures" / "drill_2595"
PINNED = {"code": {"stem": "Ornith-1.5-35B-Q4_K_M"}, "decide": {"stem": "imajev-4b-Q8_0"}, "extract": {"stem": "Qwen2.5-7B-Instruct-Q4_K_M"}}
MLX = "mlx-community/Qwen2.5-0.5B-Instruct-4bit"
T0 = 1_000_000.0


@pytest.fixture
def served(monkeypatch):
    monkeypatch.setattr(interactive, "pinned", lambda: PINNED)
    monkeypatch.setenv(gateway.ENV_VAR, str(FIXTURE / "config.yaml"))
    return drill_live.live_host().served


def judged(served_list, outcome, criterion="idle_unload"):
    row = {"at": T0 + 10, "criterion": criterion, "subject": "model", "action": "unload", "dry_run": 0, "outcome": outcome, "result": "acted"}
    rec = {"id": "d1", "job_id": 7, "started": T0, "ended": T0 + 20, "served": served_list}
    src = dv.Sources(probe_rows=lambda: [], watchdog_rows=lambda a, b: [row], job=lambda i: None)
    return {c["id"]: c for c in dv.judge(rec, src, T0 + 20 + dv.AFTER_S + 1)["criteria"]}["unloads"]


def test_the_served_set_is_the_pinned_stems_and_what_a_lane_alias_reaches(served):
    assert served() == ["Ornith-1.5-35B-Q4_K_M", "Qwen2.5-7B-Instruct-Q4_K_M", "imajev-4b-Q8_0"]


def test_an_eval_home_mlx_model_a_nickname_or_a_candidate_alias_reaches_is_not_served(served):
    got = served()
    assert not [s for s in got if s.startswith("mlx-community/")]
    assert not {"Qwen3-4B-Instruct-2507-Q4_K_M", "google_gemma-3-12b-it-Q4_K_M", "claude-opus-5-5"} & set(got)


def test_the_eval_watchdogs_idle_unload_of_an_mlx_candidate_passes_the_drill(served):
    got = judged(served(), f"unloaded mlx {MLX}")
    assert got["status"] == dv.PASS


def test_an_unload_of_a_model_a_lane_routes_to_still_fails_the_drill(served):
    for model in ("Ornith-1.5-35B-Q4_K_M", "Qwen2.5-7B-Instruct-Q4_K_M", "imajev-4b-Q8_0"):
        got = judged(served(), f"unloaded router {model}")
        assert got["status"] == dv.FAIL and model in got["evidence"]


def lane_to(tmp_path, monkeypatch, lane, stem, base="8082"):
    text = (FIXTURE / "config.served.yaml").read_text(encoding="utf-8")
    head, _, rest = text.partition(f"- model_name: sohot-{lane}\n")
    body, _, tail = rest.partition("\n- model_name:")
    body = body.replace("openai/Ornith-1.5-35B-Q4_K_M", f"openai/{stem}").replace("8082", base)
    (tmp_path / "config.served.yaml").write_text(f"{head}- model_name: sohot-{lane}\n{body}\n- model_name:{tail}", encoding="utf-8")
    monkeypatch.setattr(interactive, "pinned", lambda: PINNED)
    monkeypatch.setenv(gateway.ENV_VAR, str(tmp_path / "config.yaml"))
    return drill_live.live_host().served


def test_a_lane_alias_routed_to_an_mlx_stem_makes_that_stem_served(tmp_path, monkeypatch):
    got = lane_to(tmp_path, monkeypatch, "svg", MLX, "8081")()
    assert MLX in got
    assert judged(got, f"unloaded mlx {MLX}")["status"] == dv.FAIL


def test_a_lanes_fallback_stem_is_served(tmp_path, monkeypatch):
    text = (FIXTURE / "config.served.yaml").read_text(encoding="utf-8").replace(
        "- model_name: sohot-claims@local\n  fallback_for: sohot-claims\n  litellm_params:\n    model: openai/Qwen2.5-7B-Instruct-Q4_K_M",
        "- model_name: sohot-claims@local\n  fallback_for: sohot-claims\n  litellm_params:\n    model: openai/Qwen3-4B-Instruct-2507-Q4_K_M")
    (tmp_path / "config.served.yaml").write_text(text, encoding="utf-8")
    monkeypatch.setattr(interactive, "pinned", lambda: PINNED)
    monkeypatch.setenv(gateway.ENV_VAR, str(tmp_path / "config.yaml"))
    assert "Qwen3-4B-Instruct-2507-Q4_K_M" in drill_live.live_host().served()


def test_the_fixture_is_not_all_of_the_gateway_every_alias_kind_is_in_it():
    names = [e["model_name"] for e in gateway.load(FIXTURE / "config.served.yaml")["model_list"]]
    assert any(n.startswith("mlx-community/") for n in names) and "local-small" in names and "cloud-opus" in names
    assert "sohot-web" in names and "sohot-claims@local" in names
