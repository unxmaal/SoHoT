import json
import os
import subprocess
from pathlib import Path

SAMPLE = Path(__file__).resolve().parent / "sample.txt"
TOOL = Path.cwd() / "tool.py"
PYTHON = os.environ["PYTHON"]


def _run(*args):
    return subprocess.run([PYTHON, str(TOOL), *args], capture_output=True, text=True, timeout=60)


def test_json_flag_prints_a_json_object():
    out = _run("--json", str(SAMPLE))
    assert out.returncode == 0
    assert json.loads(out.stdout) == {"lines": 4, "words": 6}


def test_json_flag_after_the_path():
    out = _run(str(SAMPLE), "--json")
    assert json.loads(out.stdout) == {"lines": 4, "words": 6}


def test_plain_output_is_unchanged():
    out = _run(str(SAMPLE))
    assert out.returncode == 0
    assert out.stdout.strip() == "lines 4 words 6"
