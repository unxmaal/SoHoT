"""agent models: stable gateway names, context, output and sampling per model (#soh-os1.36)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentModel:
    name: str
    spec: str
    ctx: int
    max_out: int
    sampling: dict
    template: dict
    trained: int


AGENT_MODELS: tuple[AgentModel, ...] = (
    AgentModel("ornith-35b", "llamacpp:Ornith-1.5-35B-Q4_K_M", 131072, 16384, {}, {}, 262144),
    AgentModel(
        "qwen3-coder-30b",
        "mlx-community/Qwen3-Coder-30B-A3B-Instruct-4bit",
        65536,
        16384,
        {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "repetition_penalty": 1.05},
        {},
        262144,
    ),
    AgentModel(
        "qwen3-30b",
        "mlx-community/Qwen3-30B-A3B-Instruct-2507-4bit",
        65536,
        16384,
        {"temperature": 0.7, "top_p": 0.8, "top_k": 20},
        {},
        262144,
    ),
    AgentModel(
        "qwen3-14b",
        "mlx-community/Qwen3-14B-4bit",
        32768,
        8192,
        {"temperature": 0.6, "top_p": 0.95, "top_k": 20},
        {},
        32768,
    ),
    AgentModel(
        "gemma3-12b",
        "llamacpp:google_gemma-3-12b-it-Q4_K_M",
        65536,
        8192,
        {"temperature": 1.0, "top_p": 0.95, "top_k": 64},
        {},
        131072,
    ),
)


def by_name(name: str) -> AgentModel:
    for m in AGENT_MODELS:
        if m.name == name:
            return m
    raise KeyError(name)


def for_stem(stem: str) -> AgentModel | None:
    spec = f"llamacpp:{stem}"
    for m in AGENT_MODELS:
        if m.spec == spec:
            return m
    return None
