"""The pinned set fits the budget at the agent context. #1561, A8."""
from pathlib import Path

from harness import interactive
from tests.test_interactive_1561 import DECIDE, EXTRACT, _sized

REPO = Path(__file__).resolve().parents[1]


def test_studio_set_fits_at_agent_ctx():
    defaults = {"decide": DECIDE, "extract": "mlx-community/Qwen2.5-7B-Instruct-4bit",
                "code": "llamacpp:Ornith-1.5-35B-Q4_K_M,temperature=0.6"}
    typed = {"decide": DECIDE, "extract": "mlx-community/Qwen2.5-7B-Instruct-4bit",
             "code": "mlx-community/Qwen3-4B-Instruct-2507-4bit"}
    sizes = {DECIDE: 5.7, EXTRACT: 6.6, "Ornith-1.5-35B-Q4_K_M": 23.3, "Qwen3-4B-Instruct-2507-Q4_K_M": 7.3}
    got = interactive.choose(defaults, typed, REPO / "gateway" / "config.yaml", sized=_sized(sizes))
    assert got["lanes"]["code"]["stem"] == "Ornith-1.5-35B-Q4_K_M"
    assert got["lanes"]["code"]["why"] == "the lane's model"
    assert set(got["lanes"]) == {"decide", "extract", "code"}


def test_budget_is_forty():
    assert interactive.BUDGET_GB == 40.0
