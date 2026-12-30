import subprocess
import sys
from pathlib import Path

import tool

ROOT = Path(__file__).resolve().parent.parent


def test_count():
    assert tool.count("a b\nc\n") == (2, 3)


def test_cli_plain(tmp_path):
    sample = tmp_path / "s.txt"
    sample.write_text("a b\nc\n", encoding="utf-8")
    out = subprocess.run([sys.executable, str(ROOT / "tool.py"), str(sample)], capture_output=True, text=True)
    assert out.stdout.strip() == "lines 2 words 3"
