"""A serving-probe failure names the queue job running on this machine then, and the interactive server's log carries wall-clock time (#2392)."""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

import shells
from harness import cli, paths, workqueue as wq
from harness import memory_store as ms
from harness import serving_probe as sp
from tests import conftest

REPO = Path(__file__).resolve().parent.parent
NOW = 1_800_000_000.0


def _job(title: str, started: float, finished: float | None) -> dict:
    job = wq.add(["true"], title=title, cwd=str(paths.home()))
    assert wq._claim(job, wq.log_dir() / f"{job['id']}.log")
    conn = ms.connect()
    if finished is None:
        conn.execute("UPDATE jobs SET started_at = ? WHERE id = ?", (started, int(job["id"])))
    else:
        conn.execute("UPDATE jobs SET started_at = ?, finished_at = ?, state = 'done' WHERE id = ?", (started, finished, int(job["id"])))
    conn.commit()
    conn.close()
    return job


def _serving(tmp_path, capsys, *rows, extra=()):
    path = tmp_path / "rows.jsonl"
    sp.append(path, [{"lane": "code", "seconds": 180.0, "ok": False, "reason": "timed out", **r} for r in rows])
    assert cli.main(["serving", *extra, "--rows", str(path)]) == 0
    out = capsys.readouterr()
    return out.out + out.err


def test_a_failure_names_the_job_that_was_running_through_it(tmp_path, capsys):
    at = time.time() - 3600
    job = _job("measure nemotron", at - 600, None)
    text = _serving(tmp_path, capsys, {"at": at})
    assert f"job {job['id']}" in text and "measure nemotron" in text and "no job running" not in text


def test_a_job_that_finished_before_the_call_or_started_after_it_is_not_named(tmp_path, capsys):
    at = time.time() - 3600
    _job("ended-first", at - 900, at - 60)
    _job("started-later", at + 400, at + 900)
    text = _serving(tmp_path, capsys, {"at": at})
    assert "no job running" in text and "ended-first" not in text and "started-later" not in text


def test_a_job_that_starts_inside_the_call_s_wait_is_named(tmp_path, capsys):
    at = time.time() - 3600
    _job("starts-mid-call", at + 100, at + 900)
    assert "starts-mid-call" in _serving(tmp_path, capsys, {"at": at})


def test_an_unreadable_job_history_is_not_reported_as_no_job(tmp_path, capsys, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("store gone")
    monkeypatch.setattr(wq, "running_between", boom)
    text = _serving(tmp_path, capsys, {"at": time.time() - 60})
    assert "unreadable" in text and "store gone" in text and "no job running" not in text


def test_json_carries_the_jobs_on_the_last_failure(tmp_path, capsys):
    at = time.time() - 3600
    job = _job("measure nemotron", at - 600, None)
    text = _serving(tmp_path, capsys, {"at": at}, extra=("--json",))
    out = json.loads(next(ln for ln in text.splitlines() if ln.startswith("{")))
    got = out["lanes"]["code"]["last_failure"]["jobs"]
    assert [j["id"] for j in got] == [job["id"]] and got[0]["title"] == "measure nemotron"


def test_the_interactive_launcher_stamps_every_server_line_with_wall_clock_time(tmp_path):
    fake = tmp_path / "llama-server"
    fake.write_text("#!/bin/sh\necho first line\necho second line >&2\n", encoding="utf-8")
    fake.chmod(0o755)
    models = tmp_path / "models"
    models.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "LLAMACPP_BIN": str(fake), "LLAMACPP_MODELS_DIR": str(models),
           "LLAMACPP_SLEEP_IDLE": "-1", "LLAMACPP_PRESET": "", "LLAMACPP_LOG_STAMP": "1", "LOCALHARNESS_HOME": str(tmp_path)}
    got = subprocess.run([shells.BASH, str(REPO / "scripts" / "serve-llamacpp.sh")], env=env, cwd=REPO, capture_output=True, text=True, timeout=conftest.CHILD_RUN_S)
    lines = [ln for ln in (got.stdout + got.stderr).splitlines() if ln.endswith(("first line", "second line"))]
    assert len(lines) == 2, got.stderr
    assert all(re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} (first|second) line$", ln) for ln in lines), lines


def test_only_the_interactive_server_asks_for_stamps():
    assert "LLAMACPP_LOG_STAMP=1" in (REPO / "scripts" / "serve-interactive.sh").read_text(encoding="utf-8")
