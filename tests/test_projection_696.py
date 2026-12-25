"""A paired run's time projection is priced on this machine and per candidate, and its deadline starts at the lock. #696."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness import adopt, completion, power
from harness import memory_store as ms
from harness.commands import measure as measure_cmd
from tests import conftest
from tests.shells import BASH

REPO = Path(__file__).resolve().parents[1]


def _ns(**kw):
    base = {"repeat": 1, "effect": 0.4, "power_budget_min": 10_000_000}
    return argparse.Namespace(**{**base, **kw})


def _rows(lane, spec, seconds, per_case=4):
    from harness import holdout
    split = holdout.for_lane(lane)
    return [{"case_id": f"{c}#{k}", "candidate": spec, "passed": k % 2 == 0,
             "seconds": seconds, "peak_kb": 0, "detail": ""}
            for c in (*split.dev, *split.holdout) for k in range(1, per_case + 1)]


def _budget(lane):
    return {"max_tokens": completion.budget(lane)}


def test_the_incumbent_median_is_this_machines_not_the_one_with_most_rows(store_run):
    store_run("a-1", "code", rows=_rows("code", "inc", 10.0), hw_model="OtherBox1,1", receipt=_budget("code"))
    store_run("a-2", "code", rows=_rows("code", "inc", 10.0), hw_model="OtherBox1,1", receipt=_budget("code"))
    store_run("b-1", "code", rows=_rows("code", "inc", 100.0), receipt=_budget("code"))
    store_run("ch-1", "code", rows=_rows("code", "ch", 100.0), tier="screen", receipt=_budget("code"))
    _, plan = measure_cmd._plan(_ns(), "code", "inc", "ch")
    assert plan.projected_s == pytest.approx(plan.cases_run * 1 * 2 * 100.0)


def test_a_challenger_three_times_slower_is_priced_at_its_own_speed_and_the_inputs_are_kept(store_run):
    store_run("inc-1", "code", rows=_rows("code", "inc", 10.0), receipt=_budget("code"))
    store_run("ch-1", "code", rows=_rows("code", "ch", 30.0), tier="screen", receipt=_budget("code"))
    _, plan = measure_cmd._plan(_ns(), "code", "inc", "ch")
    assert plan.projected_s == pytest.approx(plan.cases_run * 1 * (10.0 + 30.0))
    est = plan.as_dict()["estimate"]
    assert est["incumbent_s"] == pytest.approx(10.0) and est["incumbent_source"] == "measured"
    assert est["challenger_s"] == pytest.approx(30.0) and est["challenger_source"] == "exam"


def test_a_challenger_measured_only_elsewhere_is_scaled_by_its_size(store_run):
    from harness import candidates
    store_run("inc-1", "code", rows=_rows("code", "inc", 10.0), receipt=_budget("code"))
    store_run("ch-1", "code", rows=_rows("code", "ch", 1.0), tier="screen", hw_model="OtherBox1,1",
              receipt=_budget("code"))
    conn = ms.connect()
    try:
        for name, size in (("org/inc", 10 * 1024 ** 3), ("org/ch", 40 * 1024 ** 3)):
            ms.record(conn, ms.Seen(name=name, source="t", lane="code"))
            ms.set_size(conn, name, size)
        candidates.ensure(conn, "inc", proposal="org/inc", lane="code")
        candidates.ensure(conn, "ch", proposal="org/ch", lane="code")
        conn.commit()
    finally:
        conn.close()
    _, plan = measure_cmd._plan(_ns(), "code", "inc", "ch")
    assert plan.estimate["challenger_source"] == "size ratio"
    assert plan.projected_s == pytest.approx(plan.cases_run * 1 * (10.0 + 40.0))


def test_a_challenger_nothing_is_known_about_is_priced_at_the_slowest_decode(store_run):
    store_run("inc-1", "code", rows=_rows("code", "inc", 10.0), receipt=_budget("code"))
    _, plan = measure_cmd._plan(_ns(), "code", "inc", "ch")
    floor = completion.budget("code") / completion.MIN_DECODE_TOK_S
    assert plan.estimate["challenger_source"] == "floor"
    assert plan.projected_s == pytest.approx(plan.cases_run * 1 * (10.0 + floor))


def test_an_unlisted_machine_estimates_at_the_slowest_decode_not_the_studios():
    assert power.decode_tok_s("SomeOtherBox9,9") == completion.MIN_DECODE_TOK_S
    assert power.decode_tok_s("Mac17,15") == 145.0


def test_the_deadline_rate_and_the_grace_are_registered_knobs():
    from harness import knobs
    sites = knobs.registered()
    assert "harness/power.py:DEADLINE_GRACE" in sites
    assert any(s.startswith("harness/power.py:DECODE_TOK_S") for s in sites)


HOLDER = """
import pathlib, sys, time
from harness import exclusive
release = pathlib.Path(sys.argv[2])
with exclusive.held("eval"):
    pathlib.Path(sys.argv[1]).write_text("held", encoding="utf-8")
    until = time.monotonic() + float(sys.argv[3])
    while not release.exists() and time.monotonic() < until:
        time.sleep(0.05)
"""

CHILD = """
from harness import exclusive
with exclusive.held("eval"):
    print("ran", flush=True)
"""

#: The deadline is this many times a measured uncontended run, so a slow runner scales it.
DEADLINE_OVER_BASELINE = 4.0
#: The lock stays held this many deadlines, so the wait alone is longer than the deadline.
HOLD_IN_DEADLINES = 1.5


def test_the_deadline_starts_when_the_lock_is_taken_not_at_launch(tmp_path):
    import threading
    baseline = measure_cmd._launch([sys.executable, "-c", CHILD], deadline_s=conftest.CHILD_RUN_S,
                                   cwd=str(REPO), grace_s=conftest.CHILD_RUN_S)
    assert baseline.returncode == 0 and not baseline.timed_out
    deadline_s = max(baseline.elapsed_s * DEADLINE_OVER_BASELINE, 1.0)
    marker, release = tmp_path / "held", tmp_path / "release"
    env = {k: v for k, v in os.environ.items() if k != "LH_GPU_LOCK_HELD"}
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(marker), str(release),
                               str(conftest.CHILD_RUN_S)], cwd=str(REPO), env=env)
    try:
        until = time.monotonic() + conftest.CHILD_RUN_S
        while not marker.exists() and time.monotonic() < until:
            time.sleep(0.05)
        assert marker.exists(), "the holder never took the lock"
        freed = threading.Timer(deadline_s * HOLD_IN_DEADLINES, release.touch)
        freed.start()
        began = time.monotonic()
        got = measure_cmd._launch([sys.executable, "-c", CHILD], deadline_s=deadline_s, cwd=str(REPO),
                                  grace_s=deadline_s)
        waited = time.monotonic() - began
    finally:
        release.touch()
        holder.wait(timeout=conftest.CHILD_RUN_S)
    assert waited > deadline_s, "the lock was not held longer than the deadline, so the test proves nothing"
    assert not got.timed_out, "waiting for the lock spent the run's deadline"
    assert got.returncode == 0


def _here_env():
    here = ms.this_machine()
    return {k: here[k] for k in ("hw_model", "os", "arch", "host")}


def _receipt(tmp_path, name, key, seconds, *, env=None, max_tokens=None):
    from harness import holdout
    ids = holdout.for_lane("code").holdout
    rows = [{"case_id": f"{c}#{k}", "candidate": key, "passed": i % 4 != 0, "seconds": seconds}
            for i, c in enumerate(ids) for k in (1, 2, 3)]
    head = {"modality": "code", "max_tokens": completion.budget("code") if max_tokens is None else max_tokens}
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"receipt": head, "environment": _here_env() if env is None else env,
                                "rows": rows}), encoding="utf-8")
    return path


def _power_row(tmp_path, capsys, monkeypatch, served, *extra, challenger=""):
    from harness import candidates, cli
    monkeypatch.setattr(adopt, "default_for", lambda lane, fallback, *a, **k: served)
    key = candidates.key_of(served)
    files = [_receipt(tmp_path, "results", key, 2.0)]
    files += [_receipt(tmp_path, f"x{i}", key, 50.0, **kw) for i, kw in enumerate(extra)]
    argv = ["adopt", "--json", "--power", "--lane", "code"]
    argv += [x for f in files for x in ("--receipt", str(f))]
    argv += ["--challenger", challenger] if challenger else []
    assert cli.main(argv) == 0
    return json.loads(capsys.readouterr().out)["lanes"][0]


def test_adopt_power_prices_a_best_of_3_incumbent_at_its_calls(tmp_path, capsys, monkeypatch):
    row = _power_row(tmp_path, capsys, monkeypatch, "best-of:3:llamacpp:Ornith-1.5-35B-Q4_K_M",
                     challenger="best-of:3:llamacpp:Ornith-1.5-35B-Q4_K_M")
    assert row["projected_s"] == pytest.approx(row["cases"] * row["repeat"] * 6 * 2.0 / 3)
    assert row["calls"] == 6


def test_adopt_power_prices_a_named_challenger_at_its_own_calls_and_speed(tmp_path, capsys, monkeypatch):
    row = _power_row(tmp_path, capsys, monkeypatch, "best-of:3:llamacpp:Ornith-1.5-35B-Q4_K_M",
                     challenger="llamacpp:Nobody-Measured-This-1B")
    floor = completion.budget("code") / completion.MIN_DECODE_TOK_S
    assert row["calls"] == 4
    assert row["estimate"]["challenger_source"] == "floor"
    assert row["projected_s"] == pytest.approx(row["cases"] * row["repeat"] * (2.0 + floor))


def test_adopt_power_with_no_challenger_prices_one_shaped_like_the_incumbent(tmp_path, capsys, monkeypatch):
    row = _power_row(tmp_path, capsys, monkeypatch, "best-of:3:llamacpp:Ornith-1.5-35B-Q4_K_M")
    assert row["calls"] == 6
    assert row["estimate"]["challenger_source"] == "like incumbent"


def test_adopt_power_reads_a_receipts_median_only_at_this_budget_on_this_machine(tmp_path, capsys, monkeypatch):
    other = {**_here_env(), "hw_model": "OtherBox1,1", "host": "elsewhere"}
    row = _power_row(tmp_path, capsys, monkeypatch, "llamacpp:Ornith-1.5-35B-Q4_K_M",
                     {"env": other}, {"max_tokens": 1234}, {"env": other}, {"max_tokens": 1234})
    assert row["estimate"]["incumbent_s"] == pytest.approx(2.0)


def test_a_method_incumbents_row_seconds_are_split_across_its_calls(tmp_path, capsys, monkeypatch):
    row = _power_row(tmp_path, capsys, monkeypatch, "best-of:3:llamacpp:Ornith-1.5-35B-Q4_K_M",
                     challenger="llamacpp:Ornith-1.5-35B-Q4_K_M")
    assert row["estimate"]["incumbent_s"] == pytest.approx(2.0 / 3)
    assert row["estimate"]["challenger_s"] == pytest.approx(2.0 / 3)
    assert row["projected_s"] == pytest.approx(row["cases"] * row["repeat"] * (2.0 + 2.0 / 3))


def test_the_decode_knob_reports_this_machines_rate(monkeypatch):
    from harness import knobs
    monkeypatch.setattr(power, "machine_key", lambda hw=None: "Mac17_15")
    assert knobs.KNOBS["decode_tok_s"].default("code") == 145.0
    monkeypatch.setattr(power, "machine_key", lambda hw=None: "SomeOtherBox9_9")
    assert knobs.KNOBS["decode_tok_s"].default("code") == completion.MIN_DECODE_TOK_S


def test_the_decode_knob_can_be_rebound_for_a_run():
    from harness import knobs
    with knobs.rebind({"decode_tok_s": 15.0}):
        assert power.decode_tok_s() == 15.0
        assert power.estimated_seconds("code") == pytest.approx(completion.budget("code") / 15.0)
    assert isinstance(power.DECODE_TOK_S, dict)


def test_sweeping_either_decode_knob_leaves_the_shared_floor_alone():
    from harness import knobs
    floor = completion.MIN_DECODE_TOK_S
    with knobs.rebind({"decode_tok_s": 15.0, "request_timeout": 999.0}):
        assert completion.MIN_DECODE_TOK_S == floor


def _discover_argv(tmp_path, extra):
    if BASH is None:
        pytest.skip("no usable bash")
    (tmp_path / "scripts").mkdir()
    shutil.copy(REPO / "scripts" / "serve-discover.sh", tmp_path / "scripts" / "serve-discover.sh")
    (tmp_path / "scripts" / "env.sh").write_text("", encoding="utf-8")
    (tmp_path / "bin").mkdir()
    uv = tmp_path / "bin" / "uv"
    uv.write_text('#!/usr/bin/env bash\nfor a in "$@"; do printf \'%s\\n\' "$a"; done\n', encoding="utf-8")
    uv.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "DISCOVER_REPEAT"}
    env.update(PATH=f"{tmp_path / 'bin'}{os.pathsep}{env.get('PATH', '')}",
               LOCALHARNESS_HOME=str(tmp_path / "home"), **extra)
    got = subprocess.run([BASH, str(tmp_path / "scripts" / "serve-discover.sh")], env=env,
                         capture_output=True, text=True)
    assert got.returncode == 0, got.stderr
    return got.stdout.splitlines()


def test_the_scheduled_sweep_leaves_repeat_to_the_power_plan(tmp_path):
    assert "--repeat" not in _discover_argv(tmp_path, {})


def test_an_owner_set_repeat_still_reaches_the_loop(tmp_path):
    argv = _discover_argv(tmp_path, {"DISCOVER_REPEAT": "5"})
    assert argv[argv.index("--repeat") + 1] == "5"
