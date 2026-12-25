"""A probe copy that has fallen behind the deployed file says so in `soh serving`, and a no-sudo step refreshes it. #2409."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from harness import cli
from harness import serving_probe as sp
from tests import conftest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "scripts" / "serving-probe-install.sh"


def _row(**kw):
    return {"lane": "svg", "at": time.time() - 60, "seconds": 1.0, "ok": True, "reason": "", **kw}


def _serving(tmp_path, capsys, rows):
    path = tmp_path / "rows.jsonl"
    sp.append(path, rows)
    assert cli.main(["serving", "--rows", str(path)]) == 0
    out = capsys.readouterr()
    return out.out + out.err


def test_soh_serving_names_the_refresh_step_for_a_row_with_an_old_digest(tmp_path, capsys):
    text = _serving(tmp_path, capsys, [_row(probe="0" * sp.DIGEST_CHARS)])
    line = next(ln for ln in text.splitlines() if "stale" in ln)
    assert "0" * sp.DIGEST_CHARS in line and sp.digest() in line and "serving-probe-install.sh --refresh" in line


def test_soh_serving_is_silent_for_the_current_digest_and_for_rows_without_one(tmp_path, capsys):
    assert "stale" not in _serving(tmp_path, capsys, [_row(probe=sp.digest())])
    assert "stale" not in _serving(tmp_path, capsys, [_row()])


def test_the_newest_digest_decides_not_an_older_row(tmp_path, capsys):
    old, new = "0" * sp.DIGEST_CHARS, sp.digest()
    now = time.time()
    assert "stale" not in _serving(tmp_path, capsys, [_row(probe=old, at=now - 900), _row(probe=new, at=now - 60)])


def test_the_probe_stamps_its_digest_on_the_rows_it_writes(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "run_once", lambda url, state=None: [_row()])
    monkeypatch.setattr(sp, "ship", lambda url, path: 0)
    assert sp.main(["run", "--url", "http://x/mcp", "--rows", str(tmp_path / "rows.jsonl")]) == 0
    assert sp.load(tmp_path / "rows.jsonl")[0]["probe"] == sp.digest()


def test_the_server_keeps_the_digest_capped(tmp_path, monkeypatch):
    import pytest
    mcp_server = pytest.importorskip("harness.mcp_server")
    monkeypatch.setattr(sp, "shipped_path", lambda: tmp_path / "rows.jsonl")
    assert mcp_server.serving_rows([_row(probe="a" * 99)]) == 1
    assert sp.load(tmp_path / "rows.jsonl")[0]["probe"] == "a" * sp.DIGEST_CHARS


def _refresh(tmp_path, src_dir):
    env = {**os.environ, "SERVING_PROBE_DIR": str(tmp_path / "probe"), "SERVING_PROBE_PYTHON": sys.executable}
    return subprocess.run(["/bin/bash", str(src_dir / "scripts" / "serving-probe-install.sh"), "--refresh"], env=env, capture_output=True, text=True, timeout=conftest.CHILD_RUN_S)


def _fake_repo(tmp_path, probe_text=None):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "harness").mkdir()
    shutil.copy(INSTALL, repo / "scripts" / INSTALL.name)
    if probe_text is None:
        shutil.copy(ROOT / "harness" / "serving_probe.py", repo / "harness" / "serving_probe.py")
    else:
        (repo / "harness" / "serving_probe.py").write_text(probe_text, encoding="utf-8")
    return repo


def test_refresh_replaces_only_the_probe_file_after_it_runs_alone(tmp_path):
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "serving_probe.py").write_text("# an old copy\n", encoding="utf-8")
    (probe / "rows.jsonl").write_text(json.dumps(_row()) + "\n", encoding="utf-8")
    done = _refresh(tmp_path, _fake_repo(tmp_path))
    assert done.returncode == 0, done.stderr
    assert sp.digest(probe / "serving_probe.py") == sp.digest()
    assert sorted(p.name for p in probe.iterdir()) == ["rows.jsonl", "serving_probe.py"]
    assert len(sp.load(probe / "rows.jsonl")) == 1


def test_refresh_keeps_the_running_copy_when_the_new_one_does_not_run(tmp_path):
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "serving_probe.py").write_text("# the copy that works\n", encoding="utf-8")
    done = _refresh(tmp_path, _fake_repo(tmp_path, "import not_a_module_2409\n"))
    assert done.returncode == 1 and "not refreshed" in done.stderr
    assert (probe / "serving_probe.py").read_text(encoding="utf-8") == "# the copy that works\n"
    assert not (probe / "serving_probe.py.new").exists()


def test_refresh_without_an_installed_probe_says_to_install_it(tmp_path):
    done = _refresh(tmp_path, _fake_repo(tmp_path))
    assert done.returncode == 1 and "install the probe first" in done.stderr
