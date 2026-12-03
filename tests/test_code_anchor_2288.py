"""The code screen races an anchor subset picked from stored per-model results, and only while its leave-one-model-out validation passed. #2288."""
from __future__ import annotations

import contextlib
import json
import random
import sqlite3
from types import SimpleNamespace

import pytest

from evals import code_anchor as A
from evals import run as ev
from evals.core import load_cases
from evals.importers import CASES
from harness import holdout, screen_race

FIXTURE = A.load_fixture()
CELLS = FIXTURE["cells"]
N = A.load_anchors()["n"]


def _synthetic(models=14, cases=30, seed=1):
    rng = random.Random(seed)
    hard = {f"c{i:02}": rng.uniform(-2, 2) for i in range(cases)}
    out = {}
    for m in range(models):
        skill = rng.uniform(-2, 2)
        out[f"m{m}"] = {c: float(rng.random() < 1 / (1 + 2.718 ** (b - skill))) for c, b in hard.items()}
    return out


def test_the_committed_validation_passes_on_the_stored_runs():
    report = A.validate(CELLS)
    n = A.smallest(report)
    s = report["sizes"][n]
    assert report["models"] >= 9 and report["cases"] == len(FIXTURE["core"])
    assert n == A.load_anchors()["n"] and 0 < n < report["cases"] and A.passes(report, n)
    assert s["max_error_mean"] <= A.ERROR_BAR and not s["inversions_mean"] and s["tau_mean"] >= 0.9


def test_every_model_with_a_full_run_is_predicted_within_the_bar():
    rows = A.validate(CELLS, sizes=(N,))["sizes"][N]["rows"]
    assert len(rows) >= 9
    assert all(abs(r["mean"] - r["measured"]) <= A.ERROR_BAR for r in rows)
    assert A.kendall([r["measured"] for r in rows], [r["mean"] for r in rows]) >= 0.9


def test_the_committed_anchors_are_what_the_fixture_picks_and_validates_to():
    got = A.load_anchors()
    assert got == A.make_anchors(FIXTURE)
    assert got["n"] == N == len(got["cases"]) == got["validation"]["n"] and got["validation"]["passed"]
    assert [r["n"] for r in got["validation"]["sweep"]] == list(A.GRID)
    assert set(A.active()) == set(got["cases"])


def test_the_anchors_are_holdout_cases_of_the_code_lane():
    held = set(holdout.splits()["code"].holdout)
    assert set(A.active()) <= held and set(A.active()) <= set(FIXTURE["core"])


def test_a_failed_validation_activates_nothing():
    assert A.active({"cases": ["a", "b"], "validation": {"passed": False}}) == []
    assert A.active({"cases": ["a", "b"]}) == []
    assert A.active({"cases": ["a"], "validation": {"passed": True}}) == ["a"]


def test_a_subset_that_cannot_predict_fails_the_gate():
    cells = _synthetic()
    report = A.validate(cells, draws=5, sizes=(3, 4))
    assert report["sizes"][3]["max_error_mean"] > A.ERROR_BAR and not A.passes(report, 3)
    assert A.smallest(report) == 0


def test_the_smallest_size_must_hold_for_every_larger_size_too():
    ok = {"max_error_mean": 0.0, "inversions_mean": []}
    bad = {"max_error_mean": 1.0, "inversions_mean": []}
    report = {"cases": 50, "error_bar": 0.05, "sizes": {10: ok, 20: bad, 30: ok, 40: ok, 50: ok}}
    assert A.smallest(report) == 30
    assert A.smallest({**report, "sizes": {10: ok, 20: ok, 30: bad}}) == 0


def test_picking_holds_out_a_whole_model_family():
    cells = {"llamacpp:X": {"a": 1.0}, "plan/llamacpp:X": {"a": 0.0}, "other": {"a": 1.0}}
    assert set(A._held_out(cells, "best-of-3/llamacpp:X")) == {"other"}
    assert A.family("t-foo/llamacpp:X") == "llamacpp:X" == A.family("llamacpp:X")


def test_pick_is_deterministic_and_sized():
    cells = _synthetic()
    cases = sorted(next(iter(cells.values())))
    first = A.pick(cells, cases, 10)
    assert first == A.pick(cells, cases, 10) and len(first) == 10 and set(first) <= set(cases)
    assert set(first) <= set(A.pick(cells, cases, 20)), "subsets nest, so one ranking serves every size"


def test_kendall_and_inversions():
    assert A.kendall([1, 2, 3], [1, 2, 3]) == 1.0 and A.kendall([1, 2, 3], [3, 2, 1]) == -1.0
    assert A.kendall([1, 1, 1], [1, 2, 3]) == 0.0
    measured, predicted = {"a": 0.1, "b": 0.5, "c": 0.52}, {"a": 0.9, "b": 0.5, "c": 0.49}
    assert A.inversions(measured, predicted, 0.05) == [("a", "b"), ("a", "c")]
    assert A.inversions(measured, predicted, 0.5) == []


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="evals/code_anchor.py:extract:runs")
def test_extract_pools_every_run_and_drops_rows_that_never_ran(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("CREATE TABLE runs (id INTEGER, lane TEXT);"
                       "CREATE TABLE results (run_id INTEGER, candidate TEXT, case_id TEXT, passed INTEGER, failure_class TEXT);")
    conn.execute("INSERT INTO runs VALUES (1, 'code'), (2, 'code'), (3, 'svg')")
    rows = [(1, "m", "a", 1, ""), (2, "m", "a#1", 0, ""), (1, "m", "b", 0, "refused_by_gateway"), (1, "m", "z", 1, ""),
            (3, "m", "a", 0, ""), (1, "n", "a", 1, ""), (1, "n", "b", 1, "")]
    conn.executemany("INSERT INTO results VALUES (?,?,?,?,?)", rows)
    monkeypatch.setattr(holdout, "splits", lambda: {"code": SimpleNamespace(holdout=("a", "b"))})
    monkeypatch.setattr(A, "CORE_MIN_MODELS", 1)
    monkeypatch.setattr(A, "MIN_CELLS", 1)
    got = A.extract(conn)
    assert got["cells"]["m"] == {"a": 0.5} and got["cells"]["n"] == {"a": 1.0, "b": 1.0}
    assert got["core"] == ["a", "b"]


def _args():
    return SimpleNamespace(modality="code", screen=True)


@pytest.fixture(scope="module")
def code_cases():
    return load_cases(CASES / "code")


def _no_store(monkeypatch):
    monkeypatch.setattr("harness.runs.store", lambda conn=None: contextlib.nullcontext(None))


def _incumbent(monkeypatch, cases, rate=0.5):
    every = {holdout.base_id(c.id) for c in cases}
    monkeypatch.setattr(screen_race, "stored", lambda lane, conn: ({c: rate for c in every}, {}))
    _no_store(monkeypatch)


def test_the_screen_races_the_anchor_subset_not_six_dev_cases(code_cases, monkeypatch):
    _incumbent(monkeypatch, code_cases)
    pool = ev.screen_pool(code_cases)
    plan = ev.race_plan(_args(), pool)
    anchors = set(A.active())
    assert set(plan.order) == anchors and plan.cap == len(anchors) == N
    got = ev._screen_each(pool, {}, plan)
    assert {holdout.base_id(c.id) for c in got} == anchors and len(got) == N
    assert ev.screen_cap("code") == N and ev.screen_cap("svg") == ev.SCREEN_CASES


def test_without_validated_anchors_the_screen_is_the_six_case_race(code_cases, monkeypatch, tmp_path):
    bad = tmp_path / "a.json"
    bad.write_text(json.dumps({**A.load_anchors(), "validation": {"passed": False}}), encoding="utf-8")
    monkeypatch.setattr(A, "ANCHORS", bad)
    dev = [c.id for c in holdout.only(code_cases, "dev")][:20]
    monkeypatch.setattr(screen_race, "stored", lambda lane, conn: ({c: 0.5 for c in dev}, {}))
    _no_store(monkeypatch)
    pool = ev.screen_pool(code_cases)
    plan = ev.race_plan(_args(), pool)
    assert plan.cap == ev.SCREEN_CASES == ev.screen_cap("code")
    assert not any(A.anchored(c) for c in ev._screen_each(pool, {}, plan))


def test_a_screen_with_no_incumbent_cells_never_draws_an_anchor(code_cases, monkeypatch):
    monkeypatch.setattr(screen_race, "stored", lambda lane, conn: ({}, {}))
    _no_store(monkeypatch)
    dev = holdout.only(code_cases, "dev")[:3]
    pool = [c for c in code_cases if A.anchored(c)] + dev
    assert ev.race_plan(_args(), pool) is None
    got = ev._screen_each(pool, {("code", c.language): 6 for c in pool})
    assert {c.id for c in got} == {c.id for c in dev}


def test_the_screen_deadline_covers_the_anchor_race(monkeypatch):
    from harness import screen
    seen = []
    monkeypatch.setattr(screen, "llm_deadline_s", lambda modality, cases: seen.append((modality, cases)) or 1.0)
    screen.deadline_s("llamacpp:Some-Model-Q4_K_M", "code")
    screen.deadline_s("llamacpp:Some-Model-Q4_K_M", "svg")
    assert seen == [("code", N), ("svg", ev.SCREEN_CASES)]


def test_a_clear_loser_still_exits_the_anchor_race_long_before_the_cap():
    anchors = A.load_anchors()
    ids, inc = anchors["cases"], CELLS["llamacpp:Ornith-1.5-35B-Q4_K_M"]
    plan = screen_race.Plan("code", tuple(ids), {c: inc[c] for c in ids}, 0.10, screen_race.SCREEN_FUTILITY,
                            screen_race.SCREEN_PROMISE, anchors["n"])
    race = screen_race.Race(plan)
    for c in ids:
        if race.add(c, CELLS["LiquidAI/LFM2.5-350M"][c] >= 0.5):
            break
    assert race.decision == screen_race.DECLINE and race.cases <= anchors["n"] // 4


def test_an_engine_screen_deadline_covers_the_anchor_race_too(monkeypatch):
    from harness import engine_timeout, engines, screen
    seen = []
    monkeypatch.setattr(engines, "names", lambda: ["fakeengine"])
    monkeypatch.setattr(engines, "resolve", lambda spec: spec)
    monkeypatch.setattr(engine_timeout, "for_cases", lambda engine, cases: seen.append(cases) or 1.0)
    screen.deadline_s("fakeengine:x", "code")
    screen.deadline_s("fakeengine:x", "svg")
    assert seen == [N, ev.SCREEN_CASES]
