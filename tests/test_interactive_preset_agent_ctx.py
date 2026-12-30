"""The preset serves Ornith at its agent context. M4."""
from harness import interactive
from tests.test_context import LLAMA, write_gguf
from tests.test_interactive_1561 import URL

STEM = "Ornith-1.5-35B-Q4_K_M"


def _section(text: str, header: str) -> str:
    start = text.index(header)
    end = text.find("\n\n", start)
    return text[start:] if end < 0 else text[start:end]


def _preset_text(tmp_path):
    write_gguf(tmp_path / f"{STEM}.gguf", LLAMA)
    entry = interactive.size(STEM, tmp_path)
    plan = {"url": URL, "lanes": {"code": {**entry, "spec": f"llamacpp:{STEM}", "why": "the lane's model"}},
            "skipped": {}}
    out = tmp_path / "interactive-preset-8083.ini"
    interactive.preset(out, plan)
    return entry, out.read_text(encoding="utf-8")


def test_preset_section_for_ornith_has_its_ctx(tmp_path):
    entry, text = _preset_text(tmp_path)
    section = _section(text, f"[{STEM}]")
    assert entry["slots"] == 2
    assert "c = 131072" in section
    assert "kv-unified = true" in section


def test_default_section_keeps_pool_ctx(tmp_path):
    _, text = _preset_text(tmp_path)
    assert "c = 32768" in _section(text, "[*]")
