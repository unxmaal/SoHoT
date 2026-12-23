"""How many repeats the paired adopt gate needs to see a real difference. #479.

The gate is the exact McNemar test (paired.sign_test) on cells matched by case
and repeat. Its power is computed from the incumbent's stored per-case pass
rates p_i and the lane's minimum meaningful difference d: the challenger
passes a cell of case i with q_i = min(1, p_i + d), cells independent. A null
from a gate with too little power is reported as underpowered, never as "no
better".
"""
from __future__ import annotations

import contextlib
import functools
import math
import re
import statistics
from threading import local as _Local
from fractions import Fraction
from dataclasses import asdict, dataclass, replace

#: Power the gate must reach before a null may be read as "no better".
TARGET = 0.8
#: The most repeats the adopt command and the discover loop will spend.
CAP = 16
#: The smallest change in per-cell pass rate worth adopting for, per lane.
EFFECT = {"claims": 0.05, "code": 0.06, "decide": 0.05, "extract": 0.05, "ocr": 0.05, "pii": 0.05, "repo": 0.16,
          "retrieval": 0.05, "stt": 0.05, "svg": 0.12, "tts": 0.06, "web": 0.05}
DEFAULT_EFFECT = 0.2
#: The smallest per-cell gain worth a model switch, however little a lane's reruns flip. #1320.
MIN_EFFECT = 0.1
#: Pass rate assumed for a case the incumbent has no stored rows for.
UNSEEN = 0.5
#: Within-case correlation assumed until a repeated case measures it. #591.
DEFAULT_RHO = 1.0
#: The largest holdout cases_needed searches.
MAX_CASES = 2000
#: Minutes one challenger's paired run may spend per sweep before it pauses. #591, #813.
BUDGET_MIN = 120.0
#: The repeat run when the powered one does not fit the budget.
FALLBACK_REPEAT = 3
#: A stochastic lane whose correlation is unmeasured runs at least this, so the run measures it.
MEASURING_REPEAT = 2
#: Decode rate for a reply-budget estimate by hw_model (non-word characters as _), tokens per second; any other machine gets completion.MIN_DECODE_TOK_S. #628, #673, #696.
DECODE_TOK_S = {"Mac17_15": 145.0}
#: A paired run may run this far past max(budget, projection) before it is stopped. #673.
DEADLINE_GRACE = 1.25
#: Hours a discover loop may run from its start; a measurement running at it pauses for the next sweep. #806, #813.
SWEEP_CEILING_H = 6.0
#: Local hour by which a sweep that yielded to a deploy ends, however much of its ceiling it got back. #2097.
SWEEP_MORNING_H = 6
#: Seconds a yielded sweep waits for its deploy; past it the sweep goes on without it and yields no more. #2097.
SWEEP_YIELD_WAIT_S = 7200.0
#: Repeats past the one reaching this share of the best power buy nothing.
PLATEAU = 0.95
#: Or within this much of it.
PLATEAU_ABS = 0.01


def noise_for(lane: str) -> float:
    """The smallest gain the lane's same-config reruns let the gate see. #725."""
    return EFFECT.get((lane or "").strip().lower(), DEFAULT_EFFECT)


def used(noise: float) -> float:
    return max(float(noise), MIN_EFFECT)


def effect_for(lane: str) -> float:
    """The gain the gate is powered for: the lane's noise, never under MIN_EFFECT. #1320."""
    return used(noise_for(lane))


def effect_in(lane: str) -> float:
    """The gain the lane adopts for in its own units: a drop in its error rate on a continuous lane, else effect_for. #2181."""
    from harness import continuous
    return continuous.effect_for(lane) or effect_for(lane)


def noise_in(lane: str) -> float:
    """effect_in, with a continuous lane's noise being the effect itself."""
    from harness import continuous
    return continuous.effect_for(lane) or noise_for(lane)


def unit_of(plan) -> str:
    """What a plan's effect is a gain in: the metric a continuous plan scores, else "per cell"."""
    got = (plan.get("continuous") if isinstance(plan, dict) else getattr(plan, "continuous", None)) or {}
    return got.get("metric") or "per cell"


def unit_note(plan) -> str:
    """The unit as a suffix to a gain, empty for the pass/fail plan whose gain reads as a bare number."""
    got = unit_of(plan)
    return "" if got == "per cell" else f" {got}"


def _alpha() -> float:
    from harness import adopt
    return adopt.ALPHA


#: Below this many cells _critical sums the exact tail; above, a log-space sum decides unless it is too close to call.
EXACT_CELLS = 200
#: How far the log-space tail must sit from log(alpha / 2) for the float sum to decide.
_LOG_MARGIN = 1e-6


@functools.lru_cache(maxsize=None)
def _critical(d: int, alpha: float) -> int:
    """Fewest gains of d discordant cells that the two-sided test rejects on."""
    if d <= EXACT_CELLS or not 0 < alpha < 1:
        return _critical_exact(d, alpha)
    want = math.log(alpha / 2)
    k = max(1, int(d / 2 - 10 * math.sqrt(d)))
    term = math.lgamma(d + 1) - math.lgamma(k + 1) - math.lgamma(d - k + 1) - d * math.log(2)
    cdf = term
    if cdf > want - _LOG_MARGIN:
        return _critical_exact(d, alpha)
    for k in range(k + 1, d // 2 + 1):
        term += math.log(d - k + 1) - math.log(k)
        cdf = max(cdf, term) + math.log1p(math.exp(-abs(cdf - term)))
        if cdf > want + _LOG_MARGIN:
            return d - k + 1
        if cdf > want - _LOG_MARGIN:
            break
    return _critical_exact(d, alpha)


def _critical_exact(d: int, alpha: float) -> int:
    total = 2 ** d
    level = Fraction(alpha).limit_denominator(10 ** 9)
    tail = 0
    term = 1
    for k in range(0, d // 2 + 1):
        if k:
            term = term * (d - k + 1) // k
        tail += term
        if 2 * tail * level.denominator > level.numerator * total:
            return d - k + 1 if k else d + 1
    return d - d // 2


def effective_cells(cases: int, repeat: int, rho: float) -> int:
    """Cells worth of independent evidence: k*r shrunk by the design effect 1+(r-1)*rho."""
    if cases < 1 or repeat < 1:
        return 0
    return int(cases * repeat / design_effect(repeat, rho) + 1e-9)


def design_effect(repeat: float, rho: float) -> float:
    return 1.0 + max(0.0, repeat - 1) * min(1.0, max(0.0, rho))


def _pmf(n: int, k: int, p: float) -> float:
    if k < 0 or k > n:
        return 0.0
    if p == 0.0:
        return 1.0 if k == 0 else 0.0
    if p == 1.0:
        return 1.0 if k == n else 0.0
    log_c = math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
    return math.exp(log_c + k * math.log(p) + (n - k) * math.log(1.0 - p))


@functools.lru_cache(maxsize=4096)
def power_cells(gain: float, lose: float, n: int, alpha: float) -> float:
    """Power of the two-sided exact sign test over n independent paired cells."""
    disc = gain + lose
    if n < 1 or disc <= 0 or gain <= 0:
        return 0.0
    r = gain / disc
    mean = n * disc
    sd = math.sqrt(n * disc * (1.0 - disc))
    lo = max(1, math.floor(mean - 12.0 * sd) - 1)
    hi = min(n, math.ceil(mean + 12.0 * sd) + 1)
    total = 0.0
    if disc >= 1.0:
        weight = lambda d: _pmf(n, d, disc)  # noqa: E731
    else:
        lg, lp, lq = math.lgamma(n + 1), math.log(disc), math.log(1.0 - disc)
        weight = lambda d: math.exp(lg - math.lgamma(d + 1) - math.lgamma(n - d + 1) + d * lp + (n - d) * lq)  # noqa: E731
    for d in range(lo, hi + 1):
        need = _critical(d, alpha)
        if need > d:
            continue
        total += weight(d) * _tail(d, need, r)
    return min(1.0, total)


@functools.lru_cache(maxsize=1 << 16)
def _tail(d: int, need: int, r: float) -> float:
    """P(at least `need` gains of d discordant cells), shared by every n whose range reaches d. #1292."""
    if not 0.0 < r < 1.0 or need < 0:
        return sum(_pmf(d, j, r) for j in range(need, d + 1))
    lg, lr, lq = math.lgamma(d + 1), math.log(r), math.log(1.0 - r)
    return sum(math.exp(lg - math.lgamma(j + 1) - math.lgamma(d - j + 1) + j * lr + (d - j) * lq) for j in range(need, d + 1))


def _cell_odds(rates, effect: float) -> tuple[float, float]:
    """Per-cell P(gained) and P(lost) when the challenger is better by `effect`."""
    rates = list(rates)
    gain = sum((1 - p) * min(1.0, p + effect) for p in rates) / len(rates)
    lose = sum(p * (1 - min(1.0, p + effect)) for p in rates) / len(rates)
    return gain, lose


def power(rates, effect: float, repeat: int = 1, alpha: float | None = None,
          rho: float = 0.0, model=None) -> float:
    """P(the gate adopts) when the challenger is better by `effect` per cell.

    `rho` is the within-case correlation of repeats: at 1 a case repeated r
    times is one case, at 0 it is r independent cells. #591.
    """
    alpha = _alpha() if alpha is None else alpha
    rates = list(rates)
    if not rates or repeat < 1:
        return 0.0
    if model is not None:
        return model.power_cells(effective_cells(len(rates), repeat, rho), effect, alpha)
    gain, lose = _cell_odds(rates, effect)
    return power_cells(gain, lose, effective_cells(len(rates), repeat, rho), alpha)


def loss_odds(rows, deff: float, metric: str, floor: float) -> tuple[list[float], int, float]:
    """Per-case rates that make power() read a loss as a gain (a draw can lose when it scores above `floor`), with their repeat and rho. #690, #1504."""
    from harness import paired
    got = {k: j for k, v in paired.draws(rows, unjudged=paired.UNJUDGED_ON_A_TIMEOUT_AXIS, metric=metric).items()
           if (j := [x > floor for x in v if x is not None])}
    if not got:
        return [], 1, 0.0
    repeat = sum(map(len, got.values())) / len(got)
    rho = (deff - 1.0) / (repeat - 1.0) if repeat > 1 else 0.0
    # A loss of d from rate p has the odds of a gain of d from rate 1-p.
    return [1.0 - sum(v) / len(v) for v in got.values()], max(1, round(repeat)), rho


def mde(rates, repeat: int, alpha: float, rho: float, target: float, model=None) -> float | None:
    """Smallest per-cell gain in (0, 1] this many cases and repeats detect at `target`, rounded up to 0.001."""
    rates = list(rates)
    if not rates or power(rates, 1.0, repeat, alpha, rho, model) < target:
        return None
    lo, hi = 0.0, 1.0
    for _ in range(30):
        mid = (lo + hi) / 2
        if power(rates, mid, repeat, alpha, rho, model) >= target:
            hi = mid
        else:
            lo = mid
    e = math.ceil(hi * 1000 - 1e-9) / 1000
    while e < 1.0 and power(rates, e, repeat, alpha, rho, model) < target:
        e = round(e + 0.001, 3)
    return e


def cases_needed(rates, effect: float, *, rho: float, stochastic: bool = True,
                 alpha: float | None = None, target: float = TARGET,
                 cap: int = CAP, most: int | None = None, model=None) -> int | None:
    """The smallest holdout, at least today's, reaching `target` at some repeat up to `cap`.

    New cases are assumed to look like today's holdout. None when the incumbent
    leaves nothing to gain or no holdout up to `most` cases reaches the target.
    """
    alpha = _alpha() if alpha is None else alpha
    rates = list(rates)
    if not rates:
        return None
    gain, lose = (1.0, 0.0) if model is not None else _cell_odds(rates, effect)
    if gain <= 0 or (model is not None and model.sd_diff <= 0):
        return None
    repeats = range(1, cap + 1) if stochastic else (1,)
    at = (lambda n: model.power_cells(n, effect, alpha)) if model is not None else (
        lambda n: power_cells(gain, lose, n, alpha))
    for k in range(len(rates), (most or MAX_CASES) + 1):
        cells = {effective_cells(k, r, rho) for r in repeats}
        if any(at(n) >= target for n in cells):
            return k
    if most is None:
        from harness import cuts
        cuts.cut("harness/power.py:MAX_CASES", "holdout sizes searched for one reaching the target power", kept=0)
    return None


def icc(by_candidate) -> float | None:
    """Within-case correlation of pass/fail draws, one-way ANOVA, each candidate centred on its own mean.

    `by_candidate` is a list, per candidate, of groups of draws of one case.
    None when no case was drawn twice or nothing varies.
    """
    groups_seen = 0
    draws = 0
    ssb = ssw = 0.0
    dfb = dfw = 0
    for cand in by_candidate:
        groups = [list(g) for g in cand if len(g)]
        if not groups:
            continue
        every = [y for g in groups for y in g]
        centre = sum(every) / len(every)
        for g in groups:
            mean_g = sum(g) / len(g)
            ssb += len(g) * (mean_g - centre) ** 2
            ssw += sum((y - mean_g) ** 2 for y in g)
            dfw += len(g) - 1
            groups_seen += 1
            draws += len(g)
        dfb += len(groups) - 1
    if dfb <= 0 or dfw <= 0:
        return None
    msb, msw = ssb / dfb, ssw / dfw
    denom = msb + (draws / groups_seen - 1) * msw
    if denom == 0:
        return None
    return max(0.0, min(1.0, (msb - msw) / denom))


def rows_icc(rows, names) -> tuple[float | None, float]:
    """(rho, mean draws per case) over result rows of the named candidates."""
    from harness import holdout
    by: dict[str, dict[str, list[int]]] = {n: {} for n in names}
    for r in rows or ():
        mine = by.get(r.get("candidate"))
        if mine is not None:
            mine.setdefault(holdout.base_id(r.get("case_id")), []).append(
                int(bool(r.get("passed"))))
    groups = [g for cases in by.values() for g in cases.values()]
    repeat = sum(map(len, groups)) / len(groups) if groups else 1.0
    return icc([list(cases.values()) for cases in by.values()]), repeat


@dataclass(frozen=True)
class Plan:
    repeat: int
    power: float
    cells: int
    cases: int
    effect: float
    alpha: float
    target: float
    cap: int
    capped: bool
    stochastic: bool
    observed: int
    why: str
    rho: float = 0.0
    rho_measured: bool = False
    cases_needed: int | None = None
    needed_repeat: int | None = None
    projected_s: float | None = None
    budget_s: float | None = None
    #: Which split side runs, model calls per case across both candidates, and how many cases. #673.
    side: str = "all"
    calls: int = 2
    cases_run: int | None = None
    dev_skipped: str = ""
    deadline_s: float | None = None
    #: The smallest gain this plan detects at `target`; None when no gain reaches it. #698.
    mde: float | None = None
    #: The incumbent had no stored draws, so every rate is UNSEEN and the power is a guess. #698.
    unmeasured: bool = False
    #: Where each candidate's seconds per call came from, and the inputs. #696.
    estimate: dict | None = None
    #: Per-cell P(gained), P(lost) at `effect` over the holdout, for interim looks. #813.
    odds: tuple | None = None
    #: Budgets (sweeps) the projection spans; a run past one pauses and resumes. #813.
    sweeps: int | None = None
    #: Power at +1.00 per cell at the most repeat any run spends; 0 means no run of this holdout can decide. #1049.
    max_power: float | None = None
    #: Incumbent cells taken from stored draws under its content identity (harness.reuse.plan). #1094.
    reuse: dict | None = None
    #: The run's case order and the incumbent rate per case behind it (harness.weedout). #1439.
    order: tuple | None = None
    rates: dict | None = None
    #: Holdout cells between interim looks (looks.every), None for looks by the clock alone. #2167.
    look_cells: int | None = None
    #: The error-rate model a continuous lane is planned on (harness.continuous.Model), None for the pass/fail sign test. #2181.
    continuous: dict | None = None
    #: Holdout cases the pass/fail sign test would need at the same repeats, for a continuous lane's report. #2181.
    sign_cases_needed: int | None = None

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def enough(self) -> bool:
        return self.power >= self.target


def plan(rates, effect: float | None = None, *, stochastic: bool = True,
         alpha: float | None = None, target: float = TARGET, cap: int = CAP,
         repeat: int | None = None, observed: int = 0,
         rho: float | None = None, unmeasured: bool | None = None, model=None) -> Plan:
    """The smallest repeat reaching `target`, or `repeat` if one was chosen.

    `rho` is the incumbent's measured within-case correlation; None assumes
    DEFAULT_RHO, so an unmeasured lane is never credited with independent
    repeats. When no repeat reaches the target the plan says how many holdout
    cases would. #591.
    """
    alpha = _alpha() if alpha is None else alpha
    effect = DEFAULT_EFFECT if effect is None else effect
    rates = list(rates)
    k = len(rates)
    measured = rho is not None
    rho = DEFAULT_RHO if rho is None else rho
    need = cases_needed(rates, effect, rho=rho, stochastic=stochastic,
                        alpha=alpha, target=target, cap=cap, model=model)
    most = max(cap, repeat or 0) if stochastic else 1
    extra = {"rho": rho, "rho_measured": measured, "cases_needed": need,
             "unmeasured": observed <= 0 if unmeasured is None else unmeasured,
             "max_power": power(rates, 1.0, most, alpha, rho if measured else 0.0, model) if rates else None,
             "continuous": model.as_dict() if model is not None else None}

    def at(r: int) -> float:
        return power(rates, effect, r, alpha, rho, model)

    def made(r, got, capped, why):
        return Plan(r, got, effective_cells(k, r, rho), k, effect, alpha, target,
                    cap, capped, stochastic, observed, why, **extra,
                    mde=mde(rates, r, alpha, rho, target, model))

    more = _more_cases(rates, effect, k, need, target, model)
    if not stochastic:
        got = at(1)
        return made(1, got, False, "" if got >= target else
                    f"repeat adds no cells in this lane; {k} cases give power "
                    f"{got:.2f}, so more cases are needed: {more}")
    if repeat:
        got = at(repeat)
        return made(repeat, got, False, "" if got >= target else
                    f"chosen repeat {repeat} gives power {got:.2f}; {more}")
    powers = [at(r) for r in range(1, cap + 1)]
    for r, got in enumerate(powers, 1):
        if got >= target:
            return made(r, got, False, "")
    best = max(powers)
    r = next(i for i, got in enumerate(powers, 1)
             if got >= best * PLATEAU or best - got <= PLATEAU_ABS)
    if r < cap:
        from harness import cuts
        cuts.cut("power_plateau", "repeats past the power plateau", kept=r, dropped=cap - r)
    if not measured and r < min(MEASURING_REPEAT, cap):
        from harness import cuts
        cuts.cut("power_measuring_repeat", "repeat raised so the run measures its correlation", kept=r)
        r = max(r, min(MEASURING_REPEAT, cap))
    if r < cap and rho > 0:
        why = (f"repeats of a case are correlated (rho {rho:.2f}"
               f"{'' if measured else ', assumed until measured'}), so no repeat "
               f"up to {cap} reaches {target}: power {best:.2f} at most, already "
               f"at repeat {r}; {more}")
        return made(r, powers[r - 1], False, why)
    from harness import cuts
    cuts.cut("harness/power.py:CAP", "repeats past the cap a plan short of its power would take", value=cap, kept=cap)
    return made(cap, powers[-1], True,
                f"capped at repeat {cap} with power {powers[-1]:.2f}; {more}")


def undecidable(plan: Plan) -> bool:
    """No run of this holdout can decide: power 0 even at +1.00 per cell and every repeat up to cap. #1049."""
    return not plan.unmeasured and plan.max_power is not None and plan.max_power <= 0.0


def too_small(plan: Plan) -> int | None:
    """Holdout cases needed before any repeat can see the plan's effect, when the holdout has fewer; else None. #993."""
    if plan.enough or plan.unmeasured or plan.cases_needed is None:
        return None
    return plan.cases_needed if plan.cases_needed > plan.cases else None


def _more_cases(rates, effect, k: int, need: int | None, target: float, model=None) -> str:
    if need is None:
        if not rates or (model.sd_diff <= 0 if model is not None else _cell_odds(rates, effect)[0] <= 0):
            return ("the holdout is saturated: the incumbent passes every case, "
                    "so no number of cases can show a gain")
        return f"no holdout of up to {MAX_CASES} cases reaches {target}"
    if need <= k:
        return f"{k} holdout cases are enough"
    from harness import holdout
    return (f"{need} holdout cases would reach {target}: {need - k} more holdout "
            f"cases, about {math.ceil((need - k) / holdout.FRACTION)} more lane "
            f"cases at the {holdout.FRACTION} holdout fraction")


def projected_seconds(cases: int, repeat: int, median_s: float | None,
                      calls: int = 2) -> float | None:
    """Wall time of a paired run: every case run, every repeat, every model call of both candidates. #673."""
    if median_s is None:
        return None
    return cases * repeat * calls * median_s


def machine_key(hw_model: str | None = None) -> str:
    """This machine's (or `hw_model`'s) key in DECODE_TOK_S: hw_model with non-word characters as _. #696."""
    import re

    from harness import memory_store as ms
    hw = ms.this_machine().get("hw_model", "") if hw_model is None else hw_model
    return re.sub(r"\W", "_", hw or "")


def decode_tok_s(hw_model: str | None = None) -> float:
    """This machine's (or `hw_model`'s) registered decode rate, else the slowest the harness allows for. #696."""
    from harness import completion
    if not isinstance(DECODE_TOK_S, dict):
        return float(DECODE_TOK_S)
    return DECODE_TOK_S.get(machine_key(hw_model), completion.MIN_DECODE_TOK_S)


def estimated_seconds(lane: str, tok_s: float | None = None) -> float | None:
    """Seconds per call if every reply spends the lane's whole reply budget; None for a lane with no text. #673."""
    from harness import completion
    budget = completion.budget((lane or "").strip().lower())
    return budget / (tok_s or decode_tok_s()) if budget else None


def floor_seconds(lane: str) -> float | None:
    """Seconds per call if every reply spends the lane's budget at completion.MIN_DECODE_TOK_S. #696."""
    from harness import completion
    return estimated_seconds(lane, completion.MIN_DECODE_TOK_S)


def deadline(chosen: "Plan") -> float | None:
    """When a slice that did not pause itself is stopped: DEADLINE_GRACE past its budget, plus one case to finish. #673, #813."""
    if chosen.budget_s is None:
        return None
    cells = (chosen.cases_run or 0) * chosen.repeat
    one = (chosen.projected_s or 0.0) / cells if cells else 0.0
    return chosen.budget_s * DEADLINE_GRACE + one


def _hm(seconds: float) -> str:
    m = int(round(seconds / 60))
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{max(m, 1)}m"


def within_budget(chosen: Plan, rates, *, cases_run: int, median_s: float | None,
                  budget_s: float, explicit: bool = False, calls: int = 2) -> Plan:
    """The planned repeat if its projected time fits `budget_s`, else the fallback and what power would cost. #591."""
    def cost(r):
        return projected_seconds(cases_run, r, median_s, calls)

    run = {"calls": calls, "cases_run": cases_run}
    if explicit or not chosen.stochastic:
        return replace(chosen, projected_s=cost(chosen.repeat), budget_s=budget_s,
                       needed_repeat=chosen.repeat, **run)
    if median_s is None:
        r = min(chosen.repeat, FALLBACK_REPEAT)
        if r < chosen.repeat:
            from harness import cuts
            cuts.cut("power_fallback_repeat", "repeat of an unpriced lane", kept=r, dropped=chosen.repeat - r)
        note = (f"no measured seconds per case in this lane, so the cost of "
                f"repeat {chosen.repeat} is unknown; ran repeat {r}")
    elif cost(chosen.repeat) <= budget_s:
        return replace(chosen, projected_s=cost(chosen.repeat), budget_s=budget_s,
                       needed_repeat=chosen.repeat, **run)
    else:
        r = max(1, min(FALLBACK_REPEAT, chosen.repeat, int(budget_s // cost(1))))
        from harness import cuts
        cuts.cut("harness/power.py:BUDGET_MIN", "repeat of a paired run over its time budget", value=budget_s / 60,
                 kept=r, dropped=chosen.repeat - r)
        note = (f"repeat {chosen.repeat} for power {chosen.power:.2f} would take "
                f"{_hm(cost(chosen.repeat))}, over the {_hm(budget_s)} budget; "
                f"ran repeat {r}")
    from harness import continuous
    got = plan(rates, chosen.effect, stochastic=True, alpha=chosen.alpha,
               target=chosen.target, cap=chosen.cap, repeat=r,
               observed=chosen.observed,
               rho=chosen.rho if chosen.rho_measured else None,
               unmeasured=chosen.unmeasured, model=continuous.Model.of(chosen.continuous))
    return replace(got, needed_repeat=chosen.repeat, projected_s=cost(r),
                   budget_s=budget_s, **run,
                   why="; ".join(x for x in (note, got.why) if x))


def _row_metric(row, name: str):
    try:
        got = row["metrics"]
    except (KeyError, IndexError):
        return None
    if isinstance(got, str):
        from harness import yield_stop
        try:
            got = yield_stop.loads(got or "{}")
        except ValueError:
            return None
    value = (got or {}).get(name)
    return float(value) if isinstance(value, (int, float)) else None


def drawer(lane: str = "", scored: bool = False):
    """`draw` for one lane, with the lane's metric and direction looked up once. #2284."""
    from harness import continuous, winners
    if scored and continuous.metric_of(lane):
        metric = continuous.metric_of(lane)

        def scored_draw(row):
            got = _row_metric(row, metric)
            return continuous.SCORE_CAP if got is None else min(continuous.SCORE_CAP, max(0.0, got))
        return scored_draw
    name = winners.PRIMARY.get((lane or "").strip().lower(), "")
    if not name:
        return lambda row: int(bool(row["passed"]))
    from evals.core import direction_of
    higher = direction_of(name) == "higher"

    def primary_draw(row):
        value = _row_metric(row, name)
        if value is None:
            return int(bool(row["passed"]))
        return int(value >= 1.0 if higher else value <= 0.0)
    return primary_draw


def draw(row, lane: str = "", scored: bool = False):
    """A row's planning draw: where the gate pairs on a lane metric, whether the row's is at its best, else its pass bit; its capped error rate when `scored` on a continuous lane. #1007, #2181."""
    return drawer(lane, scored)(row)


def draws_from(rows, key: str, lane: str = "", scored: bool = False) -> tuple[dict[str, list[int]], float | None]:
    """case -> one candidate's draws (see draw), and its mean seconds per case: wall time is a sum. #796, #1007."""
    from harness import holdout
    by: dict[str, list[int]] = {}
    secs = []
    drawn = drawer(lane, scored)
    for r in rows:
        if r["candidate"] != key:
            continue
        by.setdefault(holdout.base_id(r["case_id"]), []).append(drawn(r))
        if r["seconds"] is not None:
            secs.append(float(r["seconds"]))
    return by, (statistics.fmean(secs) if secs else None)


def reply_settings(receipt, lane: str) -> tuple[int, tuple]:
    """(max_tokens, budget_ladder) a stored receipt ran at; a receipt from before #628 ran at the legacy budget. #673."""
    import json
    from evals.core import legacy_budget
    try:
        got = json.loads(receipt or "{}")
    except ValueError:
        got = {}
    budget = got.get("max_tokens")
    budget = legacy_budget(got.get("modality") or lane) if budget is None else int(budget)
    return budget, tuple(int(n) for n in got.get("budget_ladder") or ())


_prefetch = _Local()


@contextlib.contextmanager
def prefetched(conn):
    """Every measure-tier result row of every lane read in three queries, which `measured` then serves: the lane gate asks each lane for its rows several times. #2191."""
    if getattr(_prefetch, "held", None) is not None:
        yield
        return
    receipts = {r["id"]: r for r in conn.execute("SELECT id, lane, receipt, machine_id FROM runs WHERE tier = 'measure'")}
    cands = [(r["id"], r["spec"], r["receipt_key"]) for r in conn.execute("SELECT id, spec, receipt_key FROM candidates")]
    specs = {i: spec for i, spec, _ in cands}
    by: dict[str, list] = {}
    names = None
    for r in conn.execute("SELECT x.run_id, x.candidate_id, x.candidate, x.case_id, x.repeat_index, x.passed, x.seconds, "
                          "x.failure_class, x.hit_limit, x.metrics, x.attempts FROM results x JOIN runs u ON u.id = x.run_id "
                          "WHERE u.tier = 'measure' ORDER BY x.run_id, x.seq"):
        names = names or r.keys()
        row = dict(zip(names, r))
        run = receipts[row["run_id"]]
        spec = specs.get(row["candidate_id"])
        row.update(spec=row["candidate"] if spec is None else spec, receipt=run["receipt"], machine_id=run["machine_id"])
        by.setdefault(run["lane"], []).append(row)
    from harness import yield_stop
    _prefetch.held = (id(conn), by, cands)
    try:
        with yield_stop.parsed():
            yield
    finally:
        _prefetch.held = None


def measured(conn, lane: str) -> list[dict] | None:
    """The measure-tier result rows of `lane` in run, seq order when `prefetched` holds them for this store; else None."""
    held = getattr(_prefetch, "held", None)
    return held[1].get(lane, []) if held is not None and held[0] == id(conn) else None


def _candidate_rows(conn, lane: str, key: str, tiers=("measure",)) -> list:
    lane = (lane or "").strip().lower()
    held = measured(conn, lane) if tuple(tiers) == ("measure",) else None
    if held is not None:
        return [{k: r[k] for k in ("case_id", "passed", "seconds", "candidate", "metrics", "receipt", "run_id", "machine_id")}
                for r in held if r["candidate"] == key]
    marks = ",".join("?" * len(tiers))
    got = conn.execute(
        "SELECT x.case_id, x.passed, x.seconds, x.candidate, x.metrics, u.id AS run_id, u.machine_id FROM results x "
        f"JOIN runs u ON u.id = x.run_id WHERE u.lane = ? AND u.tier IN ({marks}) AND x.candidate = ?",
        (lane, *tiers, key)).fetchall()
    receipts = {r["id"]: r["receipt"] for r in conn.execute(
        f"SELECT id, receipt FROM runs WHERE id IN ({','.join('?' * len({r['run_id'] for r in got}))})",
        tuple({r["run_id"] for r in got}))} if got else {}
    return [dict(r, receipt=receipts.get(r["run_id"])) for r in got]


def _median(rows, lane: str, key: str, settings: tuple | None, machines) -> float | None:
    if machines is not None:
        rows = [r for r in rows if r["machine_id"] in set(machines)]
    if settings is not None:
        seen: dict = {}
        want = tuple(settings)
        rows = [r for r in rows
                if (seen[r["receipt"]] if r["receipt"] in seen else seen.setdefault(r["receipt"], reply_settings(r["receipt"], lane))) == want]
    return draws_from(rows, key)[1]


def mean_seconds(conn, lane: str, key: str, settings: tuple, machines) -> float | None:
    """One receipt key's mean seconds per case in a lane, at `settings` on `machines`. #810."""
    return _median(_candidate_rows(conn, lane, key), (lane or "").strip().lower(), key, settings, machines)


def served_keys(conn, lane: str, spec: str = "", cid: int | None = None) -> list[str]:
    """The receipt keys a served model's measure rows carry, under its own name and its renames, read only. #740."""
    from harness import candidates, models
    lane = (lane or "").strip().lower()
    if not spec and cid is not None:
        row = conn.execute("SELECT spec FROM candidates WHERE id = ?", (cid,)).fetchone()
        spec = row["spec"] if row else ""

    def key(name):
        try:
            return candidates.key_of(name) or name
        except Exception:  # noqa: BLE001
            return name

    names = {spec, models.resolve(spec), *models.old_names(spec), *models.old_names(models.resolve(spec))} if spec else set()
    names = sorted(n for n in names | {key(n) for n in names if n} if n)
    marks = ",".join("?" * len(names))
    held = getattr(_prefetch, "held", None)
    if held is not None and held[0] == id(conn):
        ids = {i for i, spec_, rk in held[2] if spec_ in names or rk in names} if names else set()
    else:
        ids = {r["id"] for r in conn.execute(
            f"SELECT id FROM candidates WHERE spec IN ({marks}) OR receipt_key IN ({marks})",
            (*names, *names))} if names else set()
    if cid is not None:
        ids.add(cid)
    held = measured(conn, lane)
    if held is not None:
        keys = sorted({r["candidate"] for r in held if r["candidate_id"] in ids or r["candidate"] in names}) if names or ids else []
        return keys if keys or not spec else [key(spec)]
    ids_marks = ",".join("?" * len(ids))
    keys = [r["candidate"] for r in conn.execute(
        "SELECT DISTINCT x.candidate FROM results x JOIN runs u ON u.id = x.run_id "
        f"WHERE u.lane = ? AND u.tier = 'measure' AND (x.candidate_id IN ({ids_marks}) OR x.candidate IN ({marks})) "
        "ORDER BY x.candidate", (lane, *ids, *names))] if names or ids else []
    return keys if keys or not spec else [key(spec)]


def _served_rows(conn, lane: str, spec: str = "", cid: int | None = None, on_metric: bool = True, scored: bool = False):
    lane = (lane or "").strip().lower()
    draws: dict[str, list[int]] = {}
    rows = []
    for key in served_keys(conn, lane, spec, cid):
        got = _candidate_rows(conn, lane, key)
        for case, oks in draws_from(got, key, lane if on_metric else "", scored)[0].items():
            draws.setdefault(case, []).extend(oks)
        rows += [dict(r, candidate="") for r in got]
    return draws, rows


def served_profile(conn, lane: str, spec: str = "", settings: tuple | None = None, machines=None,
                   cid: int | None = None, on_metric: bool = True, scored: bool = False) -> tuple[dict[str, list[int]], float | None]:
    """The served incumbent's draws per case over every key its rows carry, store-wide; its mean seconds only at `settings` on `machines`. #673, #696, #740."""
    draws, rows = _served_rows(conn, lane, spec, cid, on_metric, scored)
    return draws, _median(rows, (lane or "").strip().lower(), "", settings, machines)


def served_bound(conn, lane: str, spec: str, settings: tuple, machines) -> tuple[float | None, str]:
    """Seconds per case bounded by the served incumbent's receipts at other reply budgets here, and the basis. #796.

    A reply at budget B takes no longer than one at a larger budget, nor than B/b times one cut at b;
    the least such bound, capped at the whole-budget estimate."""
    lane = (lane or "").strip().lower()
    want = int(settings[0])
    rows = [r for r in _served_rows(conn, lane, spec)[1]
            if machines is None or r["machine_id"] in set(machines)]
    by: dict[int, list] = {}
    for r in rows:
        b = reply_settings(r["receipt"], lane)[0]
        if b > 0 and r["seconds"] is not None:
            by.setdefault(b, []).append(r)
    best, basis = None, ""
    for b, got in sorted(by.items()):
        mean = draws_from(got, "")[1]
        scale = 1.0 if b >= want else want / b
        if mean is not None and (best is None or mean * scale < best):
            best = mean * scale
            basis = (f"bounded at {best:.0f}s from the incumbent's {b}-token receipt(s) here "
                     f"({mean:.0f}s{'' if scale == 1.0 else f' x {want}/{b}'})")
    cap = estimated_seconds(lane)
    if best is not None and cap is not None and best > cap:
        from harness import cuts
        cuts.cut("decode_tok_s", f"{lane}: seconds per call capped at the whole-budget estimate", value=decode_tok_s())
        best, basis = cap, f"{basis}, capped at the whole {want}-token budget ({cap:.0f}s)"
    return best, basis


def unseen_note(draws: dict) -> str:
    """What a plan from no stored incumbent draws assumes, or "" when it has some. #740."""
    if any(draws.values()):
        return ""
    return f"the incumbent's pass rate is unmeasured (no stored measure rows), so the plan assumes {UNSEEN:g}"


def stored_size(conn, key: str) -> int:
    """Bytes of the proposal a receipt key or spec runs as, 0 when none is stored. #696."""
    row = conn.execute(
        "SELECT MAX(p.size_bytes) AS b FROM candidates c JOIN proposals p ON p.id = c.proposal_id "
        "WHERE c.receipt_key = ? OR c.spec = ?", (key, key)).fetchone()
    if row and row["b"]:
        return int(row["b"])
    # A model inspect sized and nothing has built a candidate for yet. #2291.
    row = conn.execute("SELECT MAX(size_bytes) AS b FROM proposals WHERE name = ? OR resolved = ?", (key, key)).fetchone()
    return int(row["b"] or 0) if row else 0


def decode_rate(conn, lane: str, keys, settings: tuple | None, machines, tiers=("measure",)) -> float | None:
    """Mean reply tokens per second the receipt keys' rows record in a lane, at `settings` on `machines`. #864."""
    import json
    keys = [k for k in dict.fromkeys(keys) if k]
    if not keys:
        return None
    lane = (lane or "").strip().lower()
    rows = conn.execute(
        "SELECT x.metrics, u.receipt, u.machine_id FROM results x JOIN runs u ON u.id = x.run_id "
        f"WHERE u.lane = ? AND u.tier IN ({','.join('?' * len(tiers))}) "
        f"AND x.candidate IN ({','.join('?' * len(keys))})", (lane, *tiers, *keys)).fetchall()
    rates = []
    for r in rows:
        if machines is not None and r["machine_id"] not in set(machines):
            continue
        if settings is not None and reply_settings(r["receipt"], lane) != tuple(settings):
            continue
        rate = json.loads(r["metrics"] or "{}").get("tokens_per_s")
        if isinstance(rate, (int, float)) and rate > 0:
            rates.append(float(rate))
    return statistics.fmean(rates) if rates else None


def exam_of(lane: str) -> tuple[frozenset, frozenset]:
    """A lane's exam case ids, and the ids a run must cover to price it: the repo screen's stratified subset, else the holdout. #1354."""
    from harness import holdout
    lane = (lane or "").strip().lower()
    split = holdout.for_lane(lane)
    need = frozenset(split.holdout)
    if lane == "repo":
        from evals import repo_screen
        try:
            need = frozenset(c.id for c in repo_screen.pick(holdout.lane_cases(lane)))
        except repo_screen.Refused:
            need = frozenset()
    return frozenset(split.dev) | frozenset(split.holdout), need


def exam_seconds(conn, lane: str, key: str, settings: tuple | None, machines,
                 exam: tuple | None = None) -> tuple[float | None, str]:
    """A candidate's mean seconds per case on its own runs here that covered this exam, at the run's budget or bounded by a larger one. #1354."""
    import json

    from harness import holdout, reasons
    lane = (lane or "").strip().lower()
    cases, need = exam_of(lane) if exam is None else exam
    if not need or settings is None:
        return None, ""
    want, ladder = int(settings[0]), tuple(settings[1] or ())
    by: dict[tuple, list] = {}
    for r in conn.execute(
            "SELECT x.run_id, x.case_id, x.seconds, x.failure_class, u.receipt, u.machine_id FROM results x "
            "JOIN runs u ON u.id = x.run_id WHERE u.lane = ? AND u.tier IN ('screen', 'measure') AND x.candidate = ?",
            (lane, key)):
        if machines is not None and r["machine_id"] not in set(machines):
            continue
        if r["seconds"] is None or (r["failure_class"] or "") in reasons.NEVER_RAN:
            continue
        try:
            harness = json.loads(r["receipt"] or "{}").get("harness")
        except ValueError:
            continue
        budget, got = reply_settings(r["receipt"], lane)
        if (harness or "patch") != "patch" or budget < want or got != ladder:
            continue
        by.setdefault((budget, r["run_id"]), []).append(r)
    covered = {k: v for k, v in by.items() if {holdout.base_id(r["case_id"]) for r in v} >= need}
    if not covered:
        return None, ""
    budget = min(b for b, _ in covered)
    rows = [r for (b, _), v in covered.items() if b == budget for r in v if holdout.base_id(r["case_id"]) in cases]
    if not rows:
        return None, ""
    run_ids = sorted({r for b, r in covered if b == budget})
    at = (f"at the {want}-token budget" if budget == want
          else f"at {budget} tokens, an upper bound at {want}")
    return (statistics.fmean(float(r["seconds"]) for r in rows),
            f"its own mean over {len(rows)} row(s) of this exam here, run(s) {', '.join(map(str, run_ids))}, {at}")


def _ran_seconds(rows) -> list[float]:
    from harness import reasons
    return [float(r["seconds"]) for r in rows if r["seconds"] is not None and (r["failure_class"] or "") not in reasons.NEVER_RAN]


def other_lane_seconds(conn, lane: str, keys, machines) -> tuple[float | None, str]:
    """Median over other lanes of a model's mean seconds per case on its measure rows here, and the basis; None where it exceeds this lane's whole-budget bound, which then binds. #2610."""
    lane = (lane or "").strip().lower()
    keys = [k for k in dict.fromkeys(keys) if k]
    if not keys:
        return None, ""
    by: dict[str, list] = {}
    for r in conn.execute(
            "SELECT u.lane, u.machine_id, x.seconds, x.failure_class FROM results x JOIN runs u ON u.id = x.run_id "
            f"WHERE u.tier = 'measure' AND u.lane NOT IN (?, '') AND x.seconds IS NOT NULL AND x.candidate IN ({','.join('?' * len(keys))})",
            (lane, *keys)):
        if machines is None or r["machine_id"] in set(machines):
            by.setdefault(r["lane"], []).append(r)
    means = {name: statistics.fmean(got) for name, rows in sorted(by.items()) if (got := _ran_seconds(rows))}
    if not means:
        return None, ""
    seconds = statistics.median(means.values())
    cap = estimated_seconds(lane)
    if cap is not None and seconds > cap:
        return None, "over"
    return seconds, f"its own mean seconds per case on {', '.join(sorted(means))} here, the median, not the {lane} lane's reply budget"


#: A method's result key from before spec keys, as best-of-3/q3-4b. #2610.
LEGACY_METHOD = re.compile(r"^[a-z]+(-[a-z]+)*-\d+/")

#: A similar-size model's parameters lie within this factor of the model's own. #2610.
SIMILAR_SIZE = 2.0


def _params_b(conn, key: str) -> float:
    """Billions of parameters a token runs through in a receipt key, 0.0 when its name says none. #2610."""
    from harness import owner_request, rank
    return owner_request.active_b(conn, key) or rank.params_b(key)


def similar_size_seconds(conn, lane: str, key: str, settings: tuple | None, machines) -> tuple[float | None, str]:
    """Seconds per case of `key` from the nearest-size model within SIMILAR_SIZE with measure rows in this lane at `settings`, scaled by size, and the basis. #2610."""
    from harness import methods
    lane = (lane or "").strip().lower()
    want = _params_b(conn, key)
    if want <= 0:
        return None, ""
    here = {}
    for r in conn.execute("SELECT id, receipt, machine_id FROM runs WHERE lane = ? AND tier = 'measure'", (lane,)):
        if machines is not None and r["machine_id"] not in set(machines):
            continue
        if settings is None or reply_settings(r["receipt"], lane) == tuple(settings):
            here[r["id"]] = r
    by: dict[str, list] = {}
    for r in conn.execute("SELECT x.run_id, x.candidate, x.seconds, x.failure_class FROM results x JOIN runs u ON u.id = x.run_id "
                          "WHERE u.lane = ? AND u.tier = 'measure' AND x.seconds IS NOT NULL", (lane,)):
        if r["run_id"] in here and r["candidate"] != key and not methods.base_of(r["candidate"]) and not LEGACY_METHOD.match(r["candidate"]):
            by.setdefault(r["candidate"], []).append(r)
    best, beyond = None, 0
    for other, rows in sorted(by.items()):
        have, got = _params_b(conn, other), _ran_seconds(rows)
        ratio = want / have if have > 0 else 0.0
        if not got or not 1 / SIMILAR_SIZE <= ratio <= SIMILAR_SIZE:
            beyond += bool(got and have > 0)
            continue
        rank_key = (abs(math.log(ratio)), -len(got))
        if best is None or rank_key < best[0]:
            best = (rank_key, other, statistics.fmean(got), ratio, have)
    if best is None:
        if beyond:
            from harness import cuts
            cuts.cut("similar_size_factor", f"{lane}: {beyond} measured model(s) beyond the size factor, so no similar-size price", value=SIMILAR_SIZE, kept=0, dropped=beyond)
        return None, ""
    _, other, mean, ratio, have = best
    return mean * ratio, f"{other}'s {mean:.1f}s per case in the {lane} lane here x {want:g}B over its {have:g}B"


def cold_seconds(conn, lane: str, keys, settings: tuple | None, machines) -> tuple[float | None, str, str]:
    """Seconds per call, source and basis of a model with no measured seconds at this lane's settings: its own on another lane, else a similar-size model's here. #2610."""
    keys = [k for k in dict.fromkeys(keys) if k]
    got, basis = other_lane_seconds(conn, lane, keys, machines)
    if got is not None:
        return got, "other-lane", basis
    if basis:
        return None, "", ""
    got, basis = similar_size_seconds(conn, lane, keys[0], settings, machines) if keys else (None, "")
    return (got, "similar-size", basis) if got is not None else (None, "", "")


def challenger_seconds(conn, lane: str, key: str, *, incumbent: str, incumbent_s: float | None,
                       settings: tuple | None, machines, incumbent_keys=(),
                       exam: tuple | None = None) -> tuple[float | None, str, str]:
    """Seconds per call of a challenger here, its source and basis: its own exam runs, decode ratio, any own rows, size, floor. #696, #1354."""
    lane = (lane or "").strip().lower()
    own, basis = exam_seconds(conn, lane, key, settings, machines, exam)
    if own is not None:
        return own, "exam", basis
    # A screen's few cases price its decode speed, not the holdout's heavy-tailed reply lengths; speed is any budget's. #864.
    mine = decode_rate(conn, lane, (key,), None, machines, ("screen", "measure"))
    theirs = decode_rate(conn, lane, (incumbent, *incumbent_keys), None, machines)
    if incumbent_s is not None and mine and theirs:
        return (incumbent_s * theirs / mine, "decode ratio",
                f"the incumbent's {incumbent_s:.0f}s x its {theirs:.1f} tok/s over the challenger's {mine:.1f} tok/s")
    own = _median(_candidate_rows(conn, lane, key, ("screen", "measure")), lane, key, settings, machines)
    if own is not None:
        return own, "measured", "its own screen or measure rows here at the run's budget"
    other, basis = other_lane_seconds(conn, lane, (key,), machines)
    if other is not None:
        return other, "other-lane", basis
    over = basis == "over"
    from harness import owner_request
    mine_b, theirs_b = owner_request.active_b(conn, key), max(
        filter(None, (owner_request.active_b(conn, k) for k in (incumbent, *incumbent_keys))), default=None)
    if incumbent_s is not None and mine_b and theirs_b:
        return (incumbent_s * mine_b / theirs_b, "active parameters",
                f"the incumbent's {incumbent_s:.0f}s x {mine_b:g}B active over its {theirs_b:g}B active")
    mine, theirs = stored_size(conn, key), max(stored_size(conn, k) for k in (incumbent, *incumbent_keys))
    if incumbent_s is not None and mine and theirs:
        return incumbent_s * mine / theirs, "size ratio", f"the incumbent's {incumbent_s:.0f}s x weights {mine}/{theirs} bytes"
    near, basis = (None, "") if over else similar_size_seconds(conn, lane, key, settings, machines)
    if near is not None:
        return near, "similar-size", basis
    floor = floor_seconds(lane)
    if floor is not None:
        return floor, "floor", "the lane's whole reply budget at the slowest decode rate allowed"
    return incumbent_s, "incumbent", "the incumbent's seconds"


def challenger_note(est: dict) -> str:
    """The plan's line on how the challenger's seconds per call were priced, or "" when it is priced as the incumbent. #1354."""
    if est.get("challenger_s") is None or est.get("challenger_source") in (None, "like incumbent"):
        return ""
    return (f"challenger seconds per call {est['challenger_s']:.0f}s by {est['challenger_source']}"
            + (f": {est['challenger_basis']}" if est.get("challenger_basis") else ""))


def _base_key(spec: str) -> str:
    """The receipt key of a method's base, or of the spec itself."""
    from harness import candidates, methods
    base = methods.base_of(spec) or spec
    try:
        return candidates.key_of(base) or base
    except Exception:  # noqa: BLE001
        return base


def expected_calls(conn, lane: str, spec: str, settings: tuple | None, *also) -> float:
    """Calls one attempt of `spec` is expected to take, from its base's stored per-case pass rates. #807."""
    from harness import methods
    if not methods.base_of(spec):
        return methods.calls(spec)
    for key in (_base_key(spec), *also):
        rows = _candidate_rows(conn, lane, key, ("screen", "measure"))
        if settings is not None:
            rows = [r for r in rows if reply_settings(r["receipt"], lane) == tuple(settings)]
        draws = draws_from(rows, key)[0]
        if draws:
            return methods.expected_calls(spec, [statistics.fmean(d) for d in draws.values()])
    return methods.calls(spec)


def pair_cost(conn, lane: str, *, incumbent: str, incumbent_spec: str, incumbent_s: float | None,
              challenger: str = "", settings: tuple | None, machines,
              incumbent_basis: str = "") -> tuple[float | None, float, dict]:
    """Mean seconds per call over both candidates, their expected calls per case, and how each was priced. #696, #796, #807."""
    tok_s = decode_tok_s()
    inc_source = "bounded" if incumbent_basis else "measured"
    if incumbent_s is None:
        incumbent_s, inc_source, incumbent_basis = cold_seconds(
            conn, lane, (incumbent, _base_key(incumbent_spec or incumbent), *served_keys(conn, lane, incumbent_spec)), settings, machines)
        if incumbent_s is None:
            incumbent_s = estimated_seconds(lane, tok_s)
            inc_source = "estimated" if incumbent_s is not None else "unknown"
    inc_calls = expected_calls(conn, lane, incumbent_spec, settings) if incumbent_spec else 1
    if incumbent_s is not None and inc_source in ("measured", "bounded"):
        incumbent_s = incumbent_s / inc_calls  # a method row's seconds are every call of the case

    if challenger:
        key = _base_key(challenger)
        known = served_keys(conn, lane, incumbent_spec) if incumbent_spec else []
        same = key in (incumbent, _base_key(incumbent_spec or incumbent), *known)
        if same:
            ch_s, ch_source, ch_basis = incumbent_s, inc_source, "the incumbent's, the same model"
        else:
            ch_s, ch_source, ch_basis = challenger_seconds(
                conn, lane, key, incumbent=incumbent, incumbent_s=incumbent_s,
                settings=settings, machines=machines, incumbent_keys=known)
        ch_calls = expected_calls(conn, lane, challenger, settings, *((incumbent, *known) if same else ()))
    else:
        ch_s, ch_source, ch_basis, ch_calls = incumbent_s, "like incumbent", "", inc_calls
    calls = round(inc_calls + ch_calls, 2)
    mean = None if incumbent_s is None or ch_s is None else (inc_calls * incumbent_s + ch_calls * ch_s) / calls
    est = {"machines": list(machines or ()), "settings": list(settings or ()), "decode_tok_s": tok_s,
           "incumbent_s": incumbent_s, "incumbent_source": inc_source, "incumbent_calls": inc_calls,
           "incumbent_basis": incumbent_basis,
           "challenger_s": ch_s, "challenger_source": ch_source, "challenger_basis": ch_basis,
           "challenger_calls": ch_calls}
    return mean, calls, est


def receipt_here(env: dict | None) -> bool:
    """Whether a receipt file's environment names this machine; one from before hosts matches its board. #696."""
    from harness import machine
    from harness import memory_store as ms
    env = env or {}
    mine = ms.this_machine().get("fingerprint") or ""
    theirs = machine.fingerprint(*(str(env.get(k) or "") for k in ("hw_model", "os", "arch", "host")))
    if theirs == "unknown":
        return False
    return theirs == mine or (not env.get("host") and mine.rsplit("/", 1)[0] == theirs)


def control_of(receipts, prefer=()) -> str:
    """The candidate a set of receipts shares: a preferred name, else the one in most receipts."""
    seen: dict[str, list[int]] = {}
    for rows in receipts:
        for name in {r.get("candidate") for r in rows}:
            got = seen.setdefault(name, [0, 0])
            got[0] += 1
            got[1] += sum(1 for r in rows if r.get("candidate") == name)
    for name in prefer:
        if name in seen:
            return name
    return max(sorted(seen), key=lambda n: tuple(seen[n]), default="")


#: Measured cases of one family before its unmeasured cases are projected from them, not from the lane's mix. #2198.
FAMILY_MIN = 5


def stratified(values: list[float], n: int) -> list[float]:
    """n deterministic draws following the empirical distribution of `values`."""
    if n == 0:
        return []
    ordered = sorted(values)
    return [ordered[int((j + 0.5) * len(ordered) / n)] for j in range(n)]


def unmeasured(draws: dict, case_ids) -> list:
    """The cases with no draws: their rates in rates_from are projected, not measured. #608."""
    return [c for c in case_ids if not draws.get(c)]


def rates_from(draws: dict, case_ids) -> tuple[dict, int]:
    """case -> pass rate; unseen cases drawn from their own family's measured rates, else the lane's (#608, #2198), else UNSEEN.

    A pooled rate would give every unseen case room to gain, but measured rates
    are bimodal: a case at 1.0 has none. A family with FAMILY_MIN measured cases
    speaks for its unmeasured ones; a saturated block is not credited the mix of
    the lane.
    """
    from harness import holdout
    measured = [sum(v) / len(v) for v in draws.values() if v]
    out = {cid: sum(draws[cid]) / len(draws[cid]) for cid in case_ids if draws.get(cid)}
    own: dict[str, list[float]] = {}
    for cid, v in draws.items():
        if v:
            own.setdefault(holdout.family(cid), []).append(sum(v) / len(v))
    groups: dict[str, list] = {}
    for cid in sorted(unmeasured(draws, case_ids)):
        groups.setdefault(holdout.family(cid), []).append(cid)
    rest = []
    for fam, ids in groups.items():
        if len(own.get(fam, ())) >= FAMILY_MIN:
            out.update(zip(ids, stratified(own[fam], len(ids))))
        else:
            rest += ids
    rest.sort()
    out.update(zip(rest, stratified(measured, len(rest)) if measured else [UNSEEN] * len(rest)))
    return {cid: out[cid] for cid in case_ids}, sum(len(draws.get(c) or ()) for c in case_ids)
