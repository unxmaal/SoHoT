"""A split machine keeps one copy of the serving state both homes use: probe rows shipped into the serving home are the ones `soh serving` and the judge read. #2545, #2322, #2541."""
from __future__ import annotations

import time

import pytest

from harness import cli, fseventsd, paths, serve_lease, serving_hold, serving_probe as sp
from tests.test_serving_shared_2418 import SHARED, homes  # noqa: F401  (the fixture)
from tests.test_serving_store_2541 import _dry


def _split(homes, monkeypatch):  # noqa: F811
    eval_home, serving = homes
    monkeypatch.setenv(paths.SHARED_ENV, SHARED)
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    monkeypatch.setenv(paths.ENV_VAR, str(serving))
    return eval_home, serving


def test_a_row_shipped_into_the_serving_home_is_counted_by_soh_serving(homes, monkeypatch, capsys):  # noqa: F811
    mcp_server = pytest.importorskip("harness.mcp_server")
    eval_home, serving = _split(homes, monkeypatch)
    lane = sorted(sp.active_lanes())[0]
    assert mcp_server.serving_rows([{"lane": lane, "at": time.time(), "seconds": 1.0, "ok": True}]) == 1
    assert not (serving / "serving" / "rows.jsonl").exists()
    monkeypatch.setenv(paths.ENV_VAR, str(eval_home))
    monkeypatch.delenv(paths.EVAL_HOME_ENV)
    assert len(sp.load(sp.shipped_path())) == 1
    assert cli.main(["serving"]) == 0
    out = capsys.readouterr()
    assert any(ln.startswith(lane) and "100% of 1" in ln for ln in (out.out + out.err).splitlines())


def test_the_machine_wide_serving_files_are_the_eval_home_s_from_both_homes(homes, monkeypatch):  # noqa: F811
    eval_home, serving = _split(homes, monkeypatch)
    from_serving = [sp.shipped_path(), serving_hold.reloads_path(), fseventsd.path(), fseventsd.restarts_path(),
                    serve_lease._dir("yielders"), serve_lease._dir("cuts")]
    monkeypatch.setenv(paths.ENV_VAR, str(eval_home))
    from_eval = [sp.shipped_path(), serving_hold.reloads_path(), fseventsd.path(), fseventsd.restarts_path(),
                 serve_lease._dir("yielders"), serve_lease._dir("cuts")]
    assert from_serving == from_eval
    assert all(str(p).startswith(str(eval_home / "serving")) for p in from_serving)


def test_a_lone_home_keeps_its_serving_state_in_itself(homes, monkeypatch):  # noqa: F811
    eval_home, _ = homes
    monkeypatch.setenv(paths.ENV_VAR, str(eval_home))
    assert sp.shipped_path() == eval_home / "serving" / "rows.jsonl"


def test_the_dry_run_names_where_probe_rows_go_for_each_home(tmp_path):
    proc = _dry(tmp_path)
    assert proc.returncode == 0, proc.stderr
    want = str(tmp_path / "eval" / "serving" / "rows.jsonl")
    assert f"probe rows, eval home     {want}" in proc.stdout
    assert f"probe rows, serving home  {want}" in proc.stdout


def test_the_dry_run_refuses_when_the_homes_would_keep_probe_rows_apart(tmp_path):
    fake = '#!/bin/sh\ncase "$*" in *--probe-rows*--serving*|*--serving*--probe-rows*) echo "serving/rows.jsonl";; *--probe-rows*) echo "eval/serving/rows.jsonl";; *) echo "sqlite x";; esac\n'
    proc = _dry(tmp_path, python3=fake)
    assert proc.returncode == 1
    assert "keep probe rows apart" in proc.stderr
