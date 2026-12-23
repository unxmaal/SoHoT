"""A serving-home process shares the eval home's gpu lock however it is started, not only under the plist environment. #2590, #2418."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from harness import exclusive, paths
from tests import conftest
from tests.test_serving_shared_2418 import homes  # noqa: F401  (the fixture)

REPO = Path(__file__).resolve().parents[1]
PLIST_ONLY = (paths.SHARED_ENV, paths.MACHINE_ENV, paths.MACHINE_FOR_ENV, exclusive.HELD_ENV, exclusive.LEASE_ENV, "LH_JOB_ID")


def _env(home, **extra):
    base = {k: v for k, v in os.environ.items() if k not in PLIST_ONLY and not k.startswith("LH_QUEUE")}
    return {**base, paths.ENV_VAR: str(home), "LOCALHARNESS_STORE": "sqlite", **extra}


def _eval_holder(eval_home):
    code = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(REPO)!r})
        from harness import exclusive
        with exclusive.held("eval"):
            print("held", flush=True)
            time.sleep(120)
    """)
    env = _env(eval_home)
    env.pop(paths.EVAL_HOME_ENV, None)
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env=env)
    assert p.stdout.readline().strip() == "held"
    return p


_SEES = textwrap.dedent(f"""
    import json, sys
    sys.path.insert(0, {str(REPO)!r})
    from harness import exclusive
    print(json.dumps({{"lock": str(exclusive.lock_path()), "taken": exclusive._taken(exclusive.lock_path()),
                      "outside": exclusive._taken(exclusive._lock_file()), "holder": exclusive.machine_holder()}}))
""")


def test_a_serving_process_without_the_plist_environment_sees_the_eval_homes_holder(homes):  # noqa: F811
    eval_home, serving = homes
    holder = _eval_holder(eval_home)
    try:
        out = subprocess.run([sys.executable, "-c", _SEES], env=_env(serving, **{paths.EVAL_HOME_ENV: str(eval_home)}),
                             capture_output=True, text=True, timeout=conftest.CHILD_RUN_S)
        assert out.returncode == 0, out.stderr
        seen = json.loads(out.stdout.strip().splitlines()[-1])
    finally:
        holder.kill()
        holder.wait()
    assert seen["lock"] == str(eval_home / "queue" / "generation.lock")
    assert seen["taken"] and seen["outside"]
    assert seen["holder"].get("pid") == holder.pid
    assert not (serving / "queue" / "generation.lock").exists()


def test_the_plist_variable_changes_nothing_either_way(homes, monkeypatch):  # noqa: F811
    eval_home, serving = homes
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    got = []
    for value in (None, "", "gateway-key", "gpu-lease generation.lock gateway-key"):
        if value is None:
            monkeypatch.delenv(paths.SHARED_ENV, raising=False)
        else:
            monkeypatch.setenv(paths.SHARED_ENV, value)
        with paths.seated(serving):
            got.append((exclusive.lock_path(), exclusive._lock_file(), paths.machine_home()))
    assert set(got) == {(eval_home / "queue" / "generation.lock",) * 2 + (eval_home,)}


def test_an_eval_home_and_a_serving_home_with_no_eval_home_named_keep_their_own(homes, monkeypatch):  # noqa: F811
    eval_home, serving = homes
    monkeypatch.delenv(paths.EVAL_HOME_ENV, raising=False)
    with paths.seated(eval_home):
        assert exclusive.lock_path() == eval_home / "queue" / "generation.lock"
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    with paths.seated(eval_home):
        assert exclusive.lock_path() == eval_home / "queue" / "generation.lock"


SOURCES = [p for d in ("harness", "scripts") for p in sorted((REPO / d).rglob("*")) if p.suffix in (".py", ".sh")]


def _hits(pattern):
    rx = re.compile(pattern)
    return sorted({p.relative_to(REPO).as_posix() for p in SOURCES if rx.search(p.read_text(encoding="utf-8", errors="replace"))})


def test_census_the_machine_lock_path_has_one_builder():
    assert _hits(r"queue\"\s*/\s*LOCK|_dir\(\)\s*/\s*LOCK|\bexclusive\.LOCK\b") == ["harness/exclusive.py"]
    text = (REPO / "harness" / "exclusive.py").read_text(encoding="utf-8")
    assert len(re.findall(r"queue\"\s*/\s*LOCK|_dir\(\)\s*/\s*LOCK", text)) == 1


def test_census_only_paths_decides_which_home_shares_and_nothing_decides_on_the_plist_variable():
    assert _hits(r"shared_machine_home\(") == ["harness/paths.py"]
    readers = _hits(r"SHARED_ENV|LH_SHARED_MACHINE")
    assert readers == ["harness/paths.py", "harness/serving_accept.py", "scripts/launchd.sh"]
    text = (REPO / "harness" / "paths.py").read_text(encoding="utf-8")
    assert not re.search(r"environ[^\n]*SHARED_ENV", text)
