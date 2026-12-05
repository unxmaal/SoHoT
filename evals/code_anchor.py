"""The code screen's anchor subset: cases picked from stored per-model results, validated leave-one-model-out. #2288."""
from __future__ import annotations

import functools
import json
import math
import random
import re
import statistics
import hashlib
from pathlib import Path

LANE = "code"
#: The subset sizes the validation tries: the smallest that passes it, and every larger one in the grid too, is the screen's size.
GRID = tuple(range(10, 136, 5))
#: A holdout case joins the core when this many stored models ran it; the subset is drawn from the core.
CORE_MIN_MODELS = 10
#: Largest gap between predicted and measured full pass rate the validation accepts: half the +0.10 gain the lane adopts for.
ERROR_BAR = 0.05
#: Ridge on every Rasch parameter (a prior of variance 1/RIDGE), so an all-pass or all-fail case stays finite.
RIDGE = 0.25
#: Random subsets the validation draws to say what picking by information buys.
DRAWS = 200
SEED = 2288
#: A model joins the fixture with at least this many core cases, so a partial run still informs the fit.
MIN_CELLS = 20
FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "code_anchor_matrix_2288.json"
ANCHORS = Path(__file__).resolve().parent / "cases" / "code" / "screen_anchors.json"
_STRATEGY = re.compile(r"^(plan|best-of-\d+|deepen|neutral|t-[^/]+)/")


def family(model: str) -> str:
    """The model a stored spec runs: the spec without a prompt-strategy prefix, so strategy arms of one model leave together."""
    return _STRATEGY.sub("", model)


def core(cells: dict, min_models: int | None = None) -> list[str]:
    """The cases at least `min_models` models ran, sorted."""
    seen: dict[str, int] = {}
    for rates in cells.values():
        for c in rates:
            seen[c] = seen.get(c, 0) + 1
    return sorted(c for c, n in seen.items() if n >= (min_models or CORE_MIN_MODELS))


def full_models(cells: dict, cases: list[str]) -> list[str]:
    """The models with a stored result on every core case: the ones the full pass rate is measured for."""
    return sorted(m for m, rates in cells.items() if all(c in rates for c in cases))


def _sig(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, x))))


def _newton(pairs, start: float) -> float:
    """The ridge-penalised maximum of sum y*log(sig(t - b)) + (1 - y)*log(1 - sig(t - b)) over t, given (y, b) pairs."""
    t = start
    for _ in range(50):
        g = -RIDGE * t + sum(y - _sig(t - b) for y, b in pairs)
        h = RIDGE + sum(_sig(t - b) * (1 - _sig(t - b)) for _, b in pairs)
        step = g / h
        t += step
        if abs(step) < 1e-9:
            break
    return t


def fit(cells: dict, cases: list[str], rounds: int = 25) -> tuple[dict, dict]:
    """(model -> ability, case -> difficulty): a Rasch fit on every stored cell of `cases`, fractional outcomes, alternating Newton steps."""
    ability = {m: 0.0 for m in cells}
    hard = {c: 0.0 for c in cases}
    by_case: dict[str, list] = {c: [] for c in cases}
    for m, rates in cells.items():
        for c, y in rates.items():
            if c in by_case:
                by_case[c].append((m, y))
    for _ in range(rounds):
        for m, rates in cells.items():
            pairs = [(y, hard[c]) for c, y in rates.items() if c in hard]
            if pairs:
                ability[m] = _newton(pairs, ability[m])
        for c in cases:
            if by_case[c]:
                hard[c] = -_newton([(y, -ability[m]) for m, y in by_case[c]], -hard[c])
    return ability, hard


def completed(cells: dict, cases: list[str], ability: dict, hard: dict) -> dict:
    """Every model's rate on every case: its stored cell, or the Rasch estimate where it has none."""
    return {m: {c: rates[c] if c in rates else _sig(ability[m] - hard[c]) for c in cases} for m, rates in cells.items()}


def ranking(cells: dict, cases: list[str], fitted: tuple | None = None) -> list[str]:
    """Every case, the one a subset of any size should keep first: backward elimination on the Rasch-completed matrix, dropping the case whose loss moves the models' mean pass rates least. The sets nest."""
    ability, hard = fitted or fit(cells, cases)
    full = completed(cells, cases, ability, hard)
    keep = list(cases)
    total = {m: sum(r.values()) for m, r in full.items()}
    want = {m: t / len(cases) for m, t in total.items()}
    dropped = []
    while len(keep) > 1:
        left = len(keep) - 1
        best = min(keep, key=lambda c: (sum((((total[m] - full[m][c]) / left) - want[m]) ** 2 for m in full), c))
        keep.remove(best)
        dropped.append(best)
        for m in full:
            total[m] -= full[m][best]
    return keep + dropped[::-1]


def pick(cells: dict, cases: list[str], n: int, fitted: tuple | None = None) -> list[str]:
    """The `n` cases that track the full mean of every fitted model, sorted."""
    return sorted(ranking(cells, cases, fitted)[:min(n, len(cases))])


def predict(hard: dict, cases: list[str], anchors: list[str], rates: dict) -> dict:
    """A model's full pass rate over `cases` from its rates on `anchors`: the plain mean there, and the Rasch estimate over every case."""
    theta = _newton([(rates[c], hard[c]) for c in anchors], 0.0)
    return {"mean": statistics.fmean(rates[c] for c in anchors),
            "irt": statistics.fmean(_sig(theta - hard[c]) for c in cases)}


def kendall(a: list[float], b: list[float]) -> float:
    """Kendall tau-b between two score lists; 0.0 when either is all ties."""
    conc = disc = ta = tb = 0
    for i in range(len(a)):
        for j in range(i + 1, len(a)):
            x, y = a[i] - a[j], b[i] - b[j]
            if x and y:
                conc, disc = (conc + 1, disc) if (x > 0) == (y > 0) else (conc, disc + 1)
            elif x:
                ta += 1
            elif y:
                tb += 1
    den = math.sqrt((conc + disc + ta) * (conc + disc + tb))
    return (conc - disc) / den if den else 0.0


def inversions(measured: dict, predicted: dict, gap: float) -> list[tuple]:
    """Model pairs measured more than `gap` apart that the prediction puts the other way round."""
    ms = sorted(measured)
    return [(a, b) for i, a in enumerate(ms) for b in ms[i + 1:]
            if abs(measured[a] - measured[b]) > gap and (measured[a] - measured[b]) * (predicted[a] - predicted[b]) < 0]


def _held_out(cells: dict, model: str) -> dict:
    gone = family(model)
    return {m: r for m, r in cells.items() if family(m) != gone}


def validate(cells: dict, sizes: tuple = GRID, error_bar: float = ERROR_BAR, draws: int = DRAWS, seed: int = SEED) -> dict:
    """Leave-one-model-out over every full-run model: the anchors and the Rasch fit see none of the model's family, then predict its measured pass rate, at each size."""
    cases = core(cells)
    full = full_models(cells, cases)
    measured = {m: statistics.fmean(cells[m][c] for c in cases) for m in full}
    rng = random.Random(seed)
    ranked = {}
    for m in full:
        train = _held_out(cells, m)
        fitted = fit(train, cases)
        ranked[m] = (ranking(train, cases, fitted), fitted[1])
    out = {"cases": len(cases), "models": len(full), "error_bar": error_bar, "sizes": {}}
    for k in sorted({min(k, len(cases)) for k in sizes}):
        rows, preds_mean, preds_irt = [], {}, {}
        for m in full:
            order, hard = ranked[m]
            got = predict(hard, cases, sorted(order[:k]), cells[m])
            preds_mean[m], preds_irt[m] = got["mean"], got["irt"]
            rows.append({"model": m, "measured": round(measured[m], 4), "mean": round(got["mean"], 4),
                         "irt": round(got["irt"], 4), "error_mean": round(abs(got["mean"] - measured[m]), 4),
                         "error_irt": round(abs(got["irt"] - measured[m]), 4)})
        base = []
        for _ in range(draws):
            sub = rng.sample(cases, k)
            base.append(max(abs(statistics.fmean(cells[m][c] for c in sub) - measured[m]) for m in full))
        names = sorted(full)
        out["sizes"][k] = {
            "rows": rows,
            "max_error_mean": max(r["error_mean"] for r in rows), "max_error_irt": max(r["error_irt"] for r in rows),
            "tau_mean": round(kendall([measured[m] for m in names], [preds_mean[m] for m in names]), 4),
            "tau_irt": round(kendall([measured[m] for m in names], [preds_irt[m] for m in names]), 4),
            "inversions_mean": inversions(measured, preds_mean, error_bar),
            "inversions_irt": inversions(measured, preds_irt, error_bar),
            "random_max_error_median": round(statistics.median(base), 4),
            "random_max_error_p90": round(sorted(base)[int(0.9 * (len(base) - 1))], 4)}
    return out


def passes(report: dict, n: int, estimator: str = "mean") -> bool:
    """The gate at size n: every full-run model's predicted pass rate within the error bar, and no pair measured further apart than it reversed."""
    s = report["sizes"].get(min(n, report["cases"]))
    return bool(s) and s[f"max_error_{estimator}"] <= report["error_bar"] and not s[f"inversions_{estimator}"]


def smallest(report: dict) -> int:
    """The smallest size that passes the gate and under which every larger size tried passes too, so a lucky size between failures never wins; 0 when none does."""
    got = 0
    for k in sorted(report["sizes"], reverse=True):
        if not passes(report, k):
            break
        got = k
    return got


def load_fixture(path: Path | None = None) -> dict:
    return json.loads(Path(path or FIXTURE).read_text(encoding="utf-8"))


def digest(path: Path | None = None) -> str:
    return hashlib.sha256(Path(path or FIXTURE).read_bytes()).hexdigest()[:16]


def extract(conn) -> dict:
    """The stored code results on the current holdout as {core, cells}: per model and core case, its pass rate over the rows that ran, from every stored run."""
    from harness import holdout, reasons
    hold = set(holdout.splits()[LANE].holdout)
    got: dict[str, dict[str, list[int]]] = {}
    for r in conn.execute("SELECT x.candidate, x.case_id, x.passed, x.failure_class FROM runs r "
                          "JOIN results x ON x.run_id = r.id WHERE r.lane = ?", (LANE,)):
        base = holdout.base_id(r["case_id"])
        if base in hold and (r["failure_class"] or "") not in reasons.NEVER_RAN:
            got.setdefault(r["candidate"], {}).setdefault(base, []).append(1 if r["passed"] else 0)
    rates = {m: {c: sum(v) / len(v) for c, v in d.items()} for m, d in got.items()}
    cases = core(rates)
    cells = {m: {c: round(d[c], 4) for c in cases if c in d} for m, d in rates.items()}
    return {"core": cases, "cells": {m: d for m, d in cells.items() if len(d) >= MIN_CELLS}}


def row(report: dict, n: int) -> dict:
    s = report["sizes"][min(n, report["cases"])]
    return {"n": n, "passed": passes(report, n), "max_error": s["max_error_mean"], "tau": s["tau_mean"],
            "inversions": len(s["inversions_mean"]), "random_max_error_median": s["random_max_error_median"]}


def make_anchors(fixture: dict, report: dict | None = None) -> dict:
    """The anchors file for a fixture: the smallest size that passes the gate, its cases, its validation row and the whole sweep; no cases when none passes."""
    cells = fixture["cells"]
    cases = core(cells)
    report = report or validate(cells)
    n = smallest(report)
    chosen = pick(cells, cases, n) if n else []
    return {"lane": LANE, "n": n, "cases": chosen, "fixture": FIXTURE.name,
            "validation": {"passed": bool(n), "estimator": "mean", "models": report["models"], "core": report["cases"],
                           "error_bar": report["error_bar"], **(row(report, n) if n else {"n": 0}),
                           "sweep": [row(report, k) for k in sorted(report["sizes"])]}}


@functools.lru_cache(maxsize=4)
def _read(path: str, stamp: int) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_anchors(path: Path | None = None) -> dict:
    p = Path(path) if path else ANCHORS
    return _read(str(p), p.stat().st_mtime_ns) if p.is_file() else {}


def active(anchors: dict | None = None) -> list[str]:
    """The anchor cases the code screen runs: the committed ones when their validation passed, else none."""
    got = load_anchors() if anchors is None else anchors
    return list(got.get("cases") or []) if (got.get("validation") or {}).get("passed") else []


def anchored(case) -> bool:
    """Whether a case is one of the active anchors."""
    from harness import holdout
    return getattr(case, "modality", "") == LANE and holdout.base_id(case.id) in set(active())
