"""Merge to live in minutes: the deploy poll runs each minute and an idle poll costs no gh call. #1684."""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

import shells
from harness import deploy

REPO = Path(__file__).resolve().parents[1]


def _git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


# --- the poll: each minute, idle costs no gh call ---------------

@pytest.fixture
def live(tmp_path):
    origin, link = tmp_path / "origin.git", tmp_path / "deploy"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(link)], check=True)
    _git(link, "config", "user.email", "t@example.invalid")
    _git(link, "config", "user.name", "t")
    _git(link, "commit", "-q", "--allow-empty", "-m", "first")
    _git(link, "push", "-q", "origin", "HEAD:main")
    return {"origin": origin, "link": link}


def _never(*a):
    raise AssertionError("an idle poll must make no gh call")


def test_an_idle_poll_makes_no_gh_call(live):
    got = deploy.poll(src=live["link"], green=_never, alert=_never, environ={})
    assert got["queued"] is None and "already deployed" in got["why"]


@pytest.mark.skipif(sys.platform != "darwin", reason="launchd units are macOS-only")
def test_the_deploy_poll_runs_every_minute(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ("DEPLOY_EVERY_MIN", "LH_ROLE")}
    proc = subprocess.run([shells.BASH, str(REPO / "scripts" / "launchd.sh"), "generate", str(tmp_path)],
                          capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    unit = plistlib.loads(next(tmp_path.glob("*.deploy.plist")).read_bytes())
    assert [c["Minute"] for c in unit["StartCalendarInterval"]] == list(range(60))
