"""A pinned model's pool reaches its agent context. M3."""
import pytest

from harness import interactive
from tests.test_context import LLAMA, write_gguf


def test_ornith_pool_cap_is_its_agent_ctx():
    assert interactive.pool_cap("Ornith-1.5-35B-Q4_K_M") == 131072


def test_unknown_stem_keeps_pool_ctx():
    assert interactive.pool_cap("imajev-4b-Q8_0") == 32768


@pytest.mark.gauntlet("one-default-tuned-for-one-member-applied-to-all", site="harness/interactive.py:shape(cap)")
def test_shape_uses_the_cap():
    assert interactive.shape(None, 262144, cap=131072) == (interactive.SLOTS, 131072, 0)
    assert interactive.shape({"n": 5, "p99": 2000, "max": 200000, "peak": 1}, 262144, cap=131072)[1] == 131072


def test_size_passes_the_pool_cap(tmp_path):
    write_gguf(tmp_path / "Ornith-1.5-35B-Q4_K_M.gguf", LLAMA)
    assert interactive.size("Ornith-1.5-35B-Q4_K_M", tmp_path)["ctx"] == 131072
