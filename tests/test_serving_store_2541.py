"""A serving home works the eval home's one store: its adoptions, watchdog rows and jobs; it never claims the store. #2541, #2322, #1935."""
from __future__ import annotations

import json
import subprocess

from harness import adopt, interactive, paths, store, store_home, watchdog as wd
from harness import drill_verdict as dv
from harness import memory_store as ms
from tests.test_serving_shared_2418 import SHARED, homes  # noqa: F401  (the fixture)
from tests.test_watchdog_record_1778 import NIGHT, _job_pause

ORNITH = "llamacpp:Ornith-1.5-35B-Q4_K_M"


def _serving(homes, monkeypatch):  # noqa: F811
    eval_home, serving = homes
    monkeypatch.setenv(paths.SHARED_ENV, SHARED)
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    monkeypatch.setenv(paths.ENV_VAR, str(eval_home))
    conn = ms.connect()
    ms.record(conn, ms.Seen(name=ORNITH, source="feeds", lane="code", kind="weights", resolved=ORNITH))
    adopt.record(conn, adopt.Verdict("code", "old", ORNITH, True, "won"))
    conn.close()
    monkeypatch.setenv(paths.ENV_VAR, str(serving))
    return eval_home, serving


def test_the_serving_home_plans_the_adopted_model_from_the_eval_store(homes, monkeypatch):  # noqa: F811
    eval_home, serving = _serving(homes, monkeypatch)
    seen = {}
    monkeypatch.setattr(interactive, "choose", lambda defaults, *a, **kw: seen.update(defaults=defaults) or {"lanes": {}})
    interactive.plan_now()
    assert seen["defaults"]["code"] == ORNITH
    assert not (serving / "discovery.db").exists(), "the serving home keeps no store of its own"


def test_the_serving_watchdog_rows_land_in_the_store_the_judge_reads(homes, monkeypatch):  # noqa: F811
    eval_home, serving = _serving(homes, monkeypatch)
    conn = ms.connect()
    _job_pause(conn, "job 6899", 6899)
    conn.close()
    assert not (serving / "discovery.db").exists()
    monkeypatch.setenv(paths.ENV_VAR, str(eval_home))
    with paths.seated(eval_home):
        judge = ms.connect()
        rows = dv.live_sources(judge).watchdog_rows(0, 1e12)
        judge.close()
    assert [(r["action"], r["job_id"]) for r in rows] == [("pause", 6899)]


def test_a_postgres_eval_store_is_the_serving_home_s_store_through_the_eval_marker(homes, monkeypatch):  # noqa: F811
    eval_home, serving = homes
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    monkeypatch.setenv(paths.ENV_VAR, str(serving))
    monkeypatch.delenv(store.BACKEND_ENV)
    assert store.backend() == store.SQLITE
    (eval_home / store.MARKER).write_text(json.dumps({"backend": "postgres", "host": "db.test", "port": 5499}), encoding="utf-8")
    assert store.backend() == store.POSTGRES and store.marker()["host"] == "db.test"
    assert "db.test" in store.dsn(environ={}, lookup=lambda *a: "pw")


def test_the_eval_home_s_own_store_is_unchanged(homes, monkeypatch):  # noqa: F811
    eval_home, _ = homes
    monkeypatch.setenv(paths.ENV_VAR, str(eval_home))
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    assert paths.store_owner() == eval_home and paths.home_db() == eval_home / "discovery.db"


def test_a_serving_home_never_takes_the_store_claim_or_settles(homes, monkeypatch):  # noqa: F811
    eval_home, serving = _serving(homes, monkeypatch)
    conn = ms.connect()
    said = store_home.refused(conn)
    assert said and "serving" in said
    assert conn.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'store_home:%'").fetchone()[0] == 0
    conn.close()
    monkeypatch.setenv(paths.ENV_VAR, str(eval_home))
    conn = ms.connect()
    assert store_home.refused(conn) == "", "the eval home still takes the claim"
    conn.close()


def _dry(tmp_path, python3=None):
    import shells
    from tests.test_serving_dryrun_2532 import GEN, _env
    env = _env(tmp_path, LH_ROLE="serving", LOCALHARNESS_HOME=str(tmp_path / "eval-serving"), LH_EVAL_HOME=str(tmp_path / "eval"))
    env = {k: v for k, v in env.items() if not k.startswith("PG")}
    if python3:
        fake = tmp_path / "fakebin" / "python3"
        fake.write_text(python3, encoding="utf-8")
        fake.chmod(0o755)
    (tmp_path / "eval").mkdir(exist_ok=True)
    return subprocess.run([shells.BASH, str(GEN), "dry-run"], capture_output=True, text=True, env=env)


def test_the_dry_run_prints_each_home_s_store(tmp_path):
    (tmp_path / "eval").mkdir(exist_ok=True)
    (tmp_path / "eval" / store.MARKER).write_text(json.dumps({"backend": "postgres", "host": "db.test", "port": 5499}), encoding="utf-8")
    proc = _dry(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "store, eval home     postgres db.test:5499/discovery" in proc.stdout
    assert "store, serving home  postgres db.test:5499/discovery" in proc.stdout


def test_the_dry_run_refuses_when_the_homes_would_work_different_stores(tmp_path):
    fake = '#!/bin/sh\ncase "$*" in *--serving*) echo "sqlite serving/discovery.db";; *) echo "postgres db.test:5499/discovery";; esac\n'
    proc = _dry(tmp_path, python3=fake)
    assert proc.returncode == 1
    assert "different stores" in proc.stderr and "sqlite serving/discovery.db" in proc.stderr
    assert "store, serving home  sqlite serving/discovery.db" in proc.stdout


def test_the_simulation_makes_one_real_gateway_call_per_pinned_lane_against_the_planned_model(tmp_path):
    from harness import serving_accept as sa
    seen = []
    got, rec = sa.simulate(tmp_path, seen=seen)
    assert got["overall"] == dv.PASS
    assert sorted(a for a, _, _ in seen) == [f"sohot-{lane}" for lane in sorted(interactive.LANES)]
    planned = {a: m for a, m, _ in seen}
    assert planned["sohot-code"] == "Ornith-1.5-35B-Q4_K_M" and {c for _, _, c in seen} == {200}
    assert [c["lane"] for c in rec["client_calls"]] == list(interactive.LANES) and all(c["ok"] for c in rec["client_calls"])


def test_the_simulation_shows_a_serving_home_on_its_own_store_as_a_model_not_found(tmp_path):
    from harness import serving_accept as sa
    seen = []
    got, rec = sa.simulate(tmp_path, "store", seen=seen)
    assert "clients" in sa.failed(got) and {c for _, _, c in seen} == {400}
    reasons = " ".join(c["reason"] for c in rec["client_calls"])
    assert "Ornith-1.5-35B-Q4_K_M" in reasons and "not found" in reasons
