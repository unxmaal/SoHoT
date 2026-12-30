"""The gateway serves every agent model by its stable name, with its context and sampling. #soh-os1.41"""
from pathlib import Path

from harness import agent_models, gateway, interactive
from tests.test_interactive_1561 import URL, _entry, held  # noqa: F401  (held is a fixture)

REPO = Path(__file__).resolve().parents[1]


def _by() -> dict:
    interactive.write({"url": URL, "bytes": 0, "lanes": {"code": _entry("Ornith-1.5-35B-Q4_K_M", 21.3)}, "skipped": {}})
    got = gateway.served(REPO / "gateway" / "config.yaml", defaults={"code": "llamacpp:Ornith-1.5-35B-Q4_K_M"}, nodes=[])
    return {e["model_name"]: e for e in got["model_list"]}


def test_every_agent_model_has_an_entry(held):
    by = _by()
    assert [by[m.name] for m in agent_models.AGENT_MODELS]


def test_entry_carries_model_info(held):
    assert _by()["ornith-35b"]["model_info"] == {"max_input_tokens": 131072, "max_output_tokens": 16384, "sohot_agent": True}


def test_entry_carries_sampling(held):
    params = _by()["qwen3-14b"]["litellm_params"]
    assert (params["temperature"], params["top_p"], params["top_k"]) == (0.6, 0.95, 20)
    assert "extra_body" not in params


def test_ornith_routes_like_its_lane(held):
    by = _by()
    assert by["ornith-35b"]["litellm_params"]["api_base"] == by["sohot-code"]["litellm_params"]["api_base"]


def test_agent_entry_is_pure():
    p = {"model": "openai/x"}
    entry = gateway.agent_entry(agent_models.by_name("qwen3-14b"), p)
    assert p == {"model": "openai/x"}
    assert entry["litellm_params"] == {"model": "openai/x", "temperature": 0.6, "top_p": 0.95, "top_k": 20}
