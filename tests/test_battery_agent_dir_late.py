from __future__ import annotations

import subprocess
from pathlib import Path

from harness import battery
from tests.test_battery_run_one import FIXTURE, _task


def test_agent_dir_follows_home_at_call_time(tmp_path, monkeypatch):
    seen = []

    def fake(argv, **kw):
        seen.append(argv)
        (Path(kw["cwd"]) / "DONE").write_text("x", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, stdout=FIXTURE, stderr="")

    monkeypatch.setenv("HOME", str(tmp_path / "h"))
    battery.run_one(_task(tmp_path), "m", 0, tmp_path / "out", run=fake)
    argv = seen[0]
    assert argv[argv.index("--agent-dir") + 1] == str(tmp_path / "h" / ".pi" / "agent")
