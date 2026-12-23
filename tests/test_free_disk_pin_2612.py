"""No test result depends on the runner's free disk: a child with its own env and the weights guard both read HF_MIN_FREE_GB. #2612."""
from __future__ import annotations

import subprocess
import sys

from harness import env
from tests import conftest

SHOW = "import os; print(os.environ.get('HF_MIN_FREE_GB', 'unset'))"


def _child(**environ) -> str:
    got = subprocess.run([sys.executable, "-c", SHOW], env={"PATH": "/usr/bin:/bin", **environ}, capture_output=True, text=True, timeout=conftest.CHILD_RUN_S)
    return got.stdout.strip()


def test_a_child_given_its_own_env_is_pinned_to_no_free_disk_floor():
    assert _child() == "0"


def test_a_test_that_sets_the_floor_keeps_it():
    assert _child(HF_MIN_FREE_GB="45") == "45"


def test_the_weights_guard_follows_the_floor_the_environment_names(tmp_path, monkeypatch):
    monkeypatch.setattr(env, "free_gb", lambda path: 5)
    monkeypatch.setenv("HF_MIN_FREE_GB", "0")
    assert env.usable(str(tmp_path))
    monkeypatch.setenv("HF_MIN_FREE_GB", "10")
    assert not env.usable(str(tmp_path))
    assert env.apply(environ={"HF_HOME": str(tmp_path), "HF_MIN_FREE_GB": "10"}) is None
    assert env.apply(environ={"HF_HOME": str(tmp_path), "HF_MIN_FREE_GB": "0"}) == str(tmp_path)
