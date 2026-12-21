"""With the serving role split off, each watchdog criterion has one acting home and the serving watchdog takes the owner's mode. #2551, #2322."""
from __future__ import annotations

import subprocess
import sys

import pytest

import shells
from harness import paths, serving_accept as sa
from harness import watchdog as wd
from harness import watchdog_observe
from tests.test_serving_role_2416 import GEN, _env, _parsed, _render, _serving
from tests.test_serving_shared_2418 import SHARED, homes  # noqa: F401  (the fixture)
from tests.test_watchdog import NIGHT, Fake, judged

darwin = pytest.mark.skipif(sys.platform != "darwin", reason="launchd is macOS-only")
GATEWAY_LOADED = ("gateway_down", "gateway_degraded")


def _mode(units: dict) -> str | None:
    return units["watchdog"]["EnvironmentVariables"].get(wd.ACT_ENV)


@darwin
def test_the_serving_watchdog_plist_carries_the_mode_the_owner_set_in_the_eval_home(tmp_path):
    (tmp_path / "eval").mkdir()
    (tmp_path / "eval" / wd.ACT_ENV).write_text("1\n", encoding="utf-8")
    (tmp_path / "eval" / wd.FILE_ENV).write_text("1\n", encoding="utf-8")
    env = _parsed(_serving(tmp_path))["watchdog"]["EnvironmentVariables"]
    assert (env[wd.ACT_ENV], env[wd.FILE_ENV]) == ("1", "1")


@darwin
def test_a_mode_the_serving_home_holds_itself_wins_over_the_eval_homes(tmp_path):
    (tmp_path / "eval").mkdir()
    (tmp_path / "eval" / wd.ACT_ENV).write_text("1\n", encoding="utf-8")
    (tmp_path / "serving").mkdir()
    (tmp_path / "serving" / wd.ACT_ENV).write_text("0\n", encoding="utf-8")
    assert _mode(_parsed(_serving(tmp_path))) == "0"


@darwin
def test_only_the_watchdog_unit_takes_the_mode(tmp_path):
    (tmp_path / "eval").mkdir()
    (tmp_path / "eval" / wd.ACT_ENV).write_text("1\n", encoding="utf-8")
    others = {n: u for n, u in _parsed(_serving(tmp_path)).items() if n != "watchdog"}
    assert others and not any(wd.ACT_ENV in u["EnvironmentVariables"] for u in others.values())


@darwin
def test_an_owner_who_never_set_the_mode_gets_a_dry_run_from_both_watchdogs(tmp_path):
    (tmp_path / "eval").mkdir()
    both = {"serving": _parsed(_serving(tmp_path))["watchdog"],
            "eval": _parsed(_render(tmp_path, "eval-units", LOCALHARNESS_HOME=str(tmp_path / "eval")))["watchdog"]}
    for unit in both.values():
        env = unit["EnvironmentVariables"]
        assert wd.ACT_ENV not in env and not wd.acting(env)


@darwin
def test_an_eval_watchdog_knows_it_is_split_only_when_the_install_says_so(tmp_path):
    lone = _parsed(_render(tmp_path, "lone", LOCALHARNESS_HOME=str(tmp_path / "eval")))
    split = _parsed(_render(tmp_path, "split", LOCALHARNESS_HOME=str(tmp_path / "eval"), LH_EVAL_SPLIT="1"))
    assert wd.SPLIT_ENV not in lone["watchdog"]["EnvironmentVariables"]
    assert split["watchdog"]["EnvironmentVariables"][wd.SPLIT_ENV] == "1"
    assert not any(wd.SPLIT_ENV in u["EnvironmentVariables"] for n, u in split.items() if n != "watchdog")


@darwin
def test_the_dry_run_prints_both_homes_modes_and_which_home_acts_on_what(tmp_path):
    eval_home = tmp_path / "eval"
    eval_home.mkdir()
    (eval_home / wd.ACT_ENV).write_text("1\n", encoding="utf-8")
    env = _env(tmp_path, LH_ROLE="serving", LOCALHARNESS_HOME=str(tmp_path / "eval-serving"), LH_EVAL_HOME=str(eval_home))
    out = subprocess.run([shells.BASH, str(GEN), "dry-run"], capture_output=True, text=True, env=env).stdout
    assert "  eval home     act=1" in out and "  serving home  act=1" in out
    serving_line = next(ln for ln in out.splitlines() if "serving home acts on:" in ln)
    eval_line = next(ln for ln in out.splitlines() if "eval home acts on:" in ln)
    assert "gateway_down" in serving_line and "gateway_down" not in eval_line and "orphan" in eval_line
    (eval_home / wd.ACT_ENV).unlink()
    out = subprocess.run([shells.BASH, str(GEN), "dry-run"], capture_output=True, text=True, env=env).stdout
    assert "  eval home     act=dry-run" in out and "  serving home  act=dry-run" in out


def test_every_criterion_has_exactly_one_acting_home_once_split():
    for c in wd.CRITERIA:
        acting = [h for h, serving in (("eval", False), ("serving", True)) if wd.acts_here(c.id, serving=serving, split=True)]
        assert acting == [wd.home_of(c.id)], c.id


def test_the_serving_homes_criteria_are_the_ones_on_units_it_runs():
    assert set(wd.SERVING_OWNED) == {"gateway_down", "gateway_degraded", "stale_mcp", "interactive_down", "tts_footprint"}
    assert set(wd.SERVING_OWNED) <= {c.id for c in wd.CRITERIA}


def test_a_lone_eval_home_acts_on_every_criterion():
    assert all(wd.acts_here(c.id, serving=False, split=False) for c in wd.CRITERIA)


def test_the_machine_wide_jobs_are_the_eval_homes_alone():
    assert {who for name, who in wd.owners() if name in wd.MACHINE_WIDE} == {"eval"}
    assert {name for name, _ in wd.owners()} == {c.id for c in wd.CRITERIA} | set(wd.MACHINE_WIDE)


@pytest.fixture
def split(homes, monkeypatch):  # noqa: F811
    eval_home, serving_home = homes
    monkeypatch.setenv(paths.SHARED_ENV, SHARED)
    monkeypatch.setenv(paths.EVAL_HOME_ENV, str(eval_home))
    monkeypatch.setenv(wd.SPLIT_ENV, "1")
    return eval_home, serving_home


def _judge_in(home, tmp_path):
    with paths.seated(home):
        _, found, skipped = judged(Fake(tmp_path, gateway=False), NIGHT)
    return {f.criterion for f in found}, skipped


def test_a_dead_gateway_is_acted_on_by_the_serving_watchdog_and_left_by_the_eval_watchdog(split, tmp_path):
    eval_home, serving_home = split
    seen_by_serving, skipped_serving = _judge_in(serving_home, tmp_path)
    seen_by_eval, skipped_eval = _judge_in(eval_home, tmp_path)
    assert "gateway_down" in seen_by_serving and "gateway_down" not in skipped_serving
    assert "gateway_down" not in seen_by_eval and "serving home's watchdog" in skipped_eval["gateway_down"]


def test_between_both_homes_every_judged_criterion_is_judged_once(split, tmp_path):
    eval_home, serving_home = split
    for home in (eval_home, serving_home):
        with paths.seated(home):
            _, _, skipped = judged(Fake(tmp_path, gateway=True), NIGHT)
        mine = {c.id for c in wd.CRITERIA if wd.acts_here(c.id, serving=home == serving_home, split=True)}
        assert not mine & {k for k, why in skipped.items() if "watchdog acts on this" in why}
    only_eval = {c.id for c in wd.CRITERIA} - set(wd.SERVING_OWNED)
    with paths.seated(serving_home):
        _, _, skipped = judged(Fake(tmp_path, gateway=True), NIGHT)
    assert only_eval <= set(skipped) and all("eval home's watchdog" in skipped[c] for c in only_eval)


class Counted(Fake):
    sent = 0

    def lanes(self, conn, now):
        Counted.sent += 1
        return []


def _wake_in(home, tmp_path, monkeypatch):
    from harness import capacity, fseventsd, memory_store as ms, owned
    ticks = []
    for mod, name in ((owned, "reap"), (capacity, "tick"), (fseventsd, "tick")):
        monkeypatch.setattr(mod, name, lambda *a, _n=f"{mod.__name__}.{name}", **k: ticks.append(_n) or [])
    Counted.sent = 0
    said = []
    with paths.seated(home):
        conn = ms.connect()
        wd.wake(conn, Counted(tmp_path), act=False, now=NIGHT, say=said.append, hold=lambda *a, **k: ticks.append("hold") or [])
        conn.close()
    return ticks, Counted.sent, said


def test_the_machine_wide_jobs_run_in_the_eval_home_and_are_left_alone_by_the_serving_home(split, tmp_path, monkeypatch):
    eval_home, serving_home = split
    ticks, sent, _ = _wake_in(eval_home, tmp_path, monkeypatch)
    assert len(ticks) == 4 and sent == 1
    ticks, sent, said = _wake_in(serving_home, tmp_path, monkeypatch)
    assert ticks == [] and sent == 0
    assert any("left to the eval home's watchdog" in line for line in said)


def test_the_acceptance_check_reads_each_installed_watchdog_by_its_plist_env():
    assert sa.watchdog_acts({"LH_WATCHDOG_ACT": "1"}, "gateway_down", serving=True)
    assert not sa.watchdog_acts({}, "gateway_down", serving=True)
    assert not sa.watchdog_acts({"LH_WATCHDOG_ACT": "1"}, "orphan", serving=True)
    assert not sa.watchdog_acts({"LH_WATCHDOG_ACT": "1", "LH_EVAL_SPLIT": "1"}, "gateway_down", serving=False)
    assert sa.watchdog_acts({"LH_WATCHDOG_ACT": "1"}, "gateway_down", serving=False)


def test_simulate_fails_when_no_installed_watchdog_would_act_on_a_dead_gateway(tmp_path):
    report, _ = sa.simulate(tmp_path / "ok")
    assert sa.failed(report) == []
    report, _ = sa.simulate(tmp_path / "bad", "gateway_watch")
    assert sa.failed(report) == ["gateway_watch"]


def test_the_owner_never_having_set_the_mode_fails_the_check_in_both_homes_and_names_why(tmp_path):
    rec = {"started": 0.0}
    facts = sa.Facts(probe_rows=lambda: [], active_lanes=lambda: [], capacity=lambda n: None, homes=lambda: {
        "serving": {"want": ["gateway", "watchdog"], "loaded": ["gateway", "watchdog"]}, "eval": {"loaded": ["watchdog"]}},
        sources=None, watchdogs=lambda: {"serving": {}, "eval": {}})
    row = sa.gateway_watched(rec, facts, 0.0)
    assert not row["ok"] and "dry run" in row["evidence"]
