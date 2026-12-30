from __future__ import annotations

import pytest

from harness import agent_models


def test_names_are_unique_and_lower_case():
    names = [m.name for m in agent_models.AGENT_MODELS]
    assert len(names) == len(set(names))
    for m in agent_models.AGENT_MODELS:
        assert m.name == m.name.lower()
        assert not any(c.isspace() for c in m.name)


def test_ctx_never_exceeds_trained():
    for m in agent_models.AGENT_MODELS:
        assert m.ctx <= m.trained, m.name


def test_max_out_below_ctx():
    for m in agent_models.AGENT_MODELS:
        assert m.max_out < m.ctx, m.name


def test_for_stem_finds_ornith():
    assert agent_models.for_stem("Ornith-1.5-35B-Q4_K_M").name == "ornith-35b"


def test_for_stem_ignores_mlx():
    assert agent_models.for_stem("mlx-community/Qwen3-14B-4bit") is None


def test_by_name_raises_on_unknown():
    with pytest.raises(KeyError):
        agent_models.by_name("nope")
