"""The probe file is copied alone to the probe machine, so it imports nothing from this repo. #2345."""
import shutil
import subprocess
import sys
from pathlib import Path

from harness import purpose
from harness import serving_probe as sp
from tests import conftest

ROOT = Path(__file__).resolve().parents[1]


def test_the_probe_marks_its_calls_as_the_harness_reads_them():
    assert (sp.CALLER_HEADER, sp.SMOKE) == (purpose.CALLER_HEADER, purpose.SMOKE)


def test_the_copied_probe_runs_alone(tmp_path):
    shutil.copy(ROOT / "harness" / "serving_probe.py", tmp_path / "serving_probe.py")
    done = subprocess.run([sys.executable, "-I", "-S", str(tmp_path / "serving_probe.py"), "--help"],
                          cwd=tmp_path, capture_output=True, text=True, timeout=conftest.CHILD_RUN_S)
    assert done.returncode == 0, done.stderr
