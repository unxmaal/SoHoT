"""Expected gain per GPU-minute for each measure-queue row, from stored paired cells, screens and pair_cost (#1315)."""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field

from harness import lanes, methods

#: Prior mean of a challenger's per-cell net gain (gained minus lost per cell) over the incumbent.
PRIOR_MEAN = -0.05
#: Prior sd of that gain, before any evidence.
PRIOR_SD = 0.3
#: Cells of evidence the prior is worth: per-cell variance over PRIOR_SD squared.
PRIOR_CELLS = 2.0
#: Prior mean of a method's net gain per cell where its lane holds no other method's paired run: it composes over the incumbent, so none is expected.
METHOD_PRIOR_MEAN = 0.0
#: Cells one paired comparison of a relative (same method head, or same family) tends to as its run grows.
RELATED_CELLS = 4.0

#: What a store read can raise when the store is a stub, missing a table, or older than this code.
_STORE_ERRORS = (AttributeError, sqlite3.Error, KeyError, TypeError)


@dataclass(frozen=True)
class Comparison:
    """One stored paired measure run of a proposal against the incumbent, recomputed from its rows."""
    run_id: int
    lane: str
    name: str
    gained: int
    lost: int
    cells: int
    at: float


@dataclass(frozen=True)
class Evidence:
    net: float
    cells: float
    source: str


@dataclass(frozen=True)
class Gain:
    name: str
    lane: str
    mean: float
    sd: float
    effect: float
    expected: float
    minutes: float | None
    evidence: tuple = ()
    why: str = ""
    first: Gain | None = None
    #: P(it beats the incumbent by the adopt effect) from its screen race (#2166); None where it has no paired screen.
    posterior: float | None = None
    #: Where a method's prior mean came from, "" for the model prior.
    prior: str = ""

    @property
    def bounded(self) -> bool:
        """Whether the price rests on a whole-reply-budget bound, not on seconds measured here; such a price only caps the cost. #2584."""
        return bool(self.minutes) and self.why == BOUND_WHY

    @property
    def basis(self) -> str:
        """"bound", "similar-size", "other-lane" or "measured" for a priced row, "" for an unpriced one. #2610."""
        if not self.minutes:
            return ""
        return "bound" if self.bounded else next((k for k, v in BASIS_WHY.items() if v == self.why), "measured")

    @property
    def key(self) -> float | None:
        """Gain per GPU-minute; behind a comparison run `first`, the pair's best prefix (Sidney's chain rule)."""
        own = None if not self.minutes else self.expected / self.minutes
        if self.first is None or self.first.key is None or own is None:
            return own if self.first is None else self.first.key
        return max(self.first.key, (self.first.expected + self.expected) / (self.first.minutes + self.minutes))

    def line(self) -> str:
        cost = f"{self.minutes:.0f} min" if self.minutes else f"unpriced ({self.why})"
        cost += f" ({self.basis})" if self.basis in BASIS_WHY else ""
        key = f"{self.key * 60:.4f}/h" if self.key is not None else "-"
        seen = ", ".join(e.source for e in self.evidence) or "no stored evidence"
        after = ""
        if self.first is not None:
            f = self.first
            after = (f", after its {f.lane} comparison (gain {f.expected:.4f}/cell over "
                     f"{f'{f.minutes:.0f} min' if f.minutes else 'unpriced'})")
        screen = f", screen posterior {self.posterior:.3f}" if self.posterior is not None else ""
        screen += f", prior {self.prior}" if self.prior else ""
        return (f"{self.name} ({self.lane}): gain {self.expected:.4f}/cell above +{self.effect:.2f} "
                f"(mean {self.mean:+.3f}, sd {self.sd:.3f}) over {cost}{after}, key {key}{screen}; {seen}")


@dataclass
class Context:
    """What scoring every row of one queue reads once."""
    conn: object
    before: float | None = None
    comparisons: list = field(default_factory=list)
    standing: object = None
    rates: dict = field(default_factory=dict)
    costs: dict = field(default_factory=dict)
    screens: dict = field(default_factory=dict)
    pools: dict = field(default_factory=dict)


def _cutoff(before: float | None) -> float:
    return math.inf if before is None else float(before)


def comparisons(conn, before: float | None = None) -> list[Comparison]:
    """Every paired measure run a proposal's adopt verdict or pause names, decided before `before`, from its rows."""
    from harness import adopt
    cut = _cutoff(before)
    try:
        links = conn.execute(
            "SELECT v.run_id, p.name, v.decided_at AS at FROM verdicts v JOIN proposals p ON p.id = v.proposal_id "
            "WHERE v.tier = ? AND v.run_id IS NOT NULL "
            "UNION ALL SELECT run_id, proposal, paused_at FROM paused_runs WHERE run_id IS NOT NULL AND proposal <> ''",
            (adopt.TIER,)).fetchall()
    except _STORE_ERRORS:
        return []
    first: dict = {}
    for run_id, name, at in links:
        if at is not None and float(at) < cut and (run_id, name) not in first:
            first[(run_id, name)] = float(at)
    out = []
    for (run_id, name), at in sorted(first.items(), key=lambda kv: kv[1]):
        got = _compare(conn, run_id, name, at, cut)
        if got is not None:
            out.append(got)
    return out


def _compare(conn, run_id: int, name: str, at: float, cut: float) -> Comparison | None:
    """The run's challenger rows (its candidate names the proposal) paired with its one other key's."""
    import json

    from harness import adopt
    run = conn.execute("SELECT lane, recorded_at FROM runs WHERE id = ? AND tier = 'measure'", (run_id,)).fetchone()
    if run is None or float(run[1] or 0) >= cut:
        return None
    rows = conn.execute(
        "SELECT x.candidate, x.case_id, x.passed, x.metrics, x.failure_class, p.name FROM results x "
        "LEFT JOIN candidates c ON c.id = x.candidate_id LEFT JOIN proposals p ON p.id = c.proposal_id "
        "WHERE x.run_id = ? ORDER BY x.seq", (run_id,)).fetchall()
    keys = {r[0] for r in rows}
    mine = {r[0] for r in rows if r[5] == name}
    if len(keys) != 2 or len(mine) != 1:
        return None
    (ch,), (inc,) = mine, keys - mine
    lane = lanes.canonical(run[0])
    got = [{"candidate": r[0], "case_id": r[1], "passed": bool(r[2]), "metrics": json.loads(r[3] or "{}"),
            "failure_class": r[4] or ""} for r in rows]
    cell = adopt.lane_cell(got, inc, ch, lane, "challenger")
    cells = cell.gained + cell.lost + cell.unchanged
    return Comparison(run_id, lane, name, cell.gained, cell.lost, cells, at) if cells else None


def _head(name: str) -> str:
    parsed = methods.parse(name)
    return parsed.method.name if parsed is not None else ""


def related(row_name: str, lane: str, c: Comparison, standing) -> str:
    """How comparison `c` bears on `row_name` in `lane`: 'own', 'method', 'family', or '' when it does not."""
    if c.lane != lane:
        return ""
    if c.name == row_name:
        return "own"
    head = _head(row_name)
    if head:
        return "method" if _head(c.name) == head else ""
    if _head(c.name) or standing is None:
        return ""
    return "family" if standing.key_of(c.name) == standing.key_of(row_name) else ""


def screen_rows(conn, name: str, lane: str, before: float | None = None) -> list[dict]:
    """The proposal's screen rows in `lane` recorded before `before`; a screen runs the challenger alone."""
    import json
    cut = _cutoff(before)
    try:
        got = conn.execute(
            "SELECT x.case_id, x.passed, x.metrics, u.recorded_at FROM results x JOIN runs u ON u.id = x.run_id "
            "JOIN candidates c ON c.id = x.candidate_id JOIN proposals p ON p.id = c.proposal_id "
            "WHERE u.tier = 'screen' AND u.lane = ? AND p.name = ? ORDER BY x.id", (lane, name)).fetchall()
    except _STORE_ERRORS:
        return []
    return [{"case_id": r[0], "passed": bool(r[1]), "metrics": json.loads(r[2] or "{}")}
            for r in got if float(r[3] or 0) < cut]


def incumbent_rates(conn, lane: str) -> dict[str, float]:
    """The served incumbent's stored pass rate per base case, on the lane's metric; {} unmeasured."""
    from harness import screen
    try:
        draws = screen.incumbent_draws(lane, conn)
    except _STORE_ERRORS:
        return {}
    return {k: sum(v) / len(v) for k, v in draws.items() if v}


def screen_evidence(rows: list[dict], rates: dict, lane: str) -> Evidence | None:
    """The screen's draws against the incumbent's rate on the same cases; None when no case is shared."""
    from harness import holdout, power
    pairs = [(power.draw(r, lane), rates[holdout.base_id(r["case_id"])]) for r in rows
             if holdout.base_id(r["case_id"]) in rates]
    if not pairs:
        return None
    return Evidence(sum(d - p for d, p in pairs), float(len(pairs)), f"screen {len(pairs)} case(s)")


def evidence(ctx: Context, name: str, lane: str) -> list[Evidence]:
    """Own paired cells and screen at full weight; a relative's n paired cells count n*R/(n+R), R = RELATED_CELLS."""
    out = []
    for c in ctx.comparisons:
        how = related(name, lane, c, ctx.standing)
        if not how:
            continue
        # A relative's cells tell its own gain; the spread between members leaves RELATED_CELLS at most for this one.
        cells = c.cells if how == "own" else c.cells * RELATED_CELLS / (c.cells + RELATED_CELLS)
        out.append(Evidence((c.gained - c.lost) * cells / c.cells, float(cells),
                            f"{how} run {c.run_id} {c.gained}/{c.lost} of {c.cells}"))
    got = screen_evidence(_screened(ctx, name, lane), _rates(ctx, lane), lane)
    if got is not None:
        out.append(got)
    return out


def _rates(ctx: Context, lane: str) -> dict:
    if lane not in ctx.rates:
        ctx.rates[lane] = incumbent_rates(ctx.conn, lane)
    return ctx.rates[lane]


def _screened(ctx: Context, name: str, lane: str) -> list[dict]:
    if (name, lane) not in ctx.screens:
        ctx.screens[(name, lane)] = screen_rows(ctx.conn, name, lane, ctx.before)
    return ctx.screens[(name, lane)]


def screen_posterior(ctx: Context, name: str, lane: str, effect: float) -> float | None:
    """P(it beats the incumbent by `effect`) from its stored screen rows raced against the incumbent's stored cells (#2166); None with no paired case."""
    from harness import screen, screen_race
    rows = _screened(ctx, name, lane)
    if not rows or lane in screen.MEDIA_LANES or lane in screen.WER_SCREENED:
        return None
    race = screen_race.replay(rows, _rates(ctx, lane), lane, effect)
    return race.p if race.cases else None


def method_prior(ctx: Context, name: str, lane: str) -> tuple[float, str]:
    """(mean, source) of a method's prior: the net gain per cell of every other method head's paired runs in `lane`, not the model prior."""
    head = _head(name)
    if not head:
        return PRIOR_MEAN, ""
    if (head, lane) not in ctx.pools:
        mine = [c for c in ctx.comparisons if c.lane == lane and _head(c.name) not in ("", head)]
        net, cells = sum(c.gained - c.lost for c in mine), sum(c.cells for c in mine)
        ctx.pools[(head, lane)] = ((net / cells, f"method pool {len(mine)} run(s), {cells} cell(s)") if cells
                                   else (METHOD_PRIOR_MEAN, "method neutral"))
    return ctx.pools[(head, lane)]


def posterior(evs, prior: float = PRIOR_MEAN) -> tuple[float, float]:
    """Mean and sd of the per-cell net gain: `prior` (PRIOR_MEAN) worth PRIOR_CELLS cells, sd PRIOR_SD."""
    n = sum(e.cells for e in evs)
    mean = (prior * PRIOR_CELLS + sum(e.net for e in evs)) / (PRIOR_CELLS + n)
    return mean, PRIOR_SD * math.sqrt(PRIOR_CELLS / (PRIOR_CELLS + n))


def expected_gain(mean: float, sd: float, effect: float) -> float:
    """E[max(0, gain - effect)] under Normal(mean, sd): a gain the gate cannot adopt is worth nothing."""
    if sd <= 0:
        return max(0.0, mean - effect)
    z = (mean - effect) / sd
    return sd * math.exp(-z * z / 2) / math.sqrt(2 * math.pi) + (mean - effect) * 0.5 * math.erfc(-z / math.sqrt(2))


#: power.pair_cost sources that are the lane's whole reply budget at a set decode rate, not seconds seen here.
BOUND_SOURCES = ("estimated", "floor", "unknown")
BOUND_WHY = "priced at the lane's whole reply budget, not measured seconds"
BASIS_WHY = {"other-lane": "priced from the same model's measured seconds on another lane",
             "similar-size": "priced from a similar-size model's measured seconds, scaled by size"}


def basis_of(est: dict) -> str:
    """How a pair's seconds per call were priced: bound, similar-size, other-lane, or measured. #2610."""
    inc, ch = est.get("incumbent_source"), est.get("challenger_source")
    if inc in BOUND_SOURCES or ch in BOUND_SOURCES:
        return "bound"
    for label in ("similar-size", "other-lane"):
        if label in (inc, ch):
            return label
    return "measured"


def minutes(conn, row: dict, lane: str) -> tuple[float | None, str]:
    """GPU-minutes one measurement takes: holdout cases x pair_cost seconds per call x its calls; None, why if unpriced."""
    from harness import adopt, holdout, screen, winners
    from harness.commands import measure as measure_cmd
    cases = len(holdout.for_lane(lane).holdout)
    if not cases:
        return None, f"the {lane} lane has no holdout cases"
    incumbent = adopt.default_for(lane, winners.typed().get(lane, ""), conn=conn)
    if not incumbent:
        return None, f"the {lane} lane has no incumbent"
    inc_spec = screen.candidate_for(lane, incumbent, conn=conn) or incumbent
    spec = screen.candidate_for(lane, row.get("name", ""), row.get("attaches_to") or "", conn=conn) or ""
    if not spec:
        return None, "no candidate spec"
    _, per_call, calls, est = measure_cmd.priced(conn, lane, inc_spec, spec)
    if per_call is None:
        return None, "no stored or estimated seconds per call"
    return cases * per_call * calls / 60.0, BOUND_WHY if (basis := basis_of(est)) == "bound" else BASIS_WHY.get(basis, "")


def context(conn, before: float | None = None) -> Context:
    from harness import family
    return Context(conn, before, comparisons(conn, before), family.standing(conn))


def score(ctx: Context, row: dict, want: str = "", gated: bool = False) -> Gain:
    """The row's gain and price; `gated`, the repo-lane comparison its gate runs first is priced with it."""
    from dataclasses import replace

    from harness import power, repo_gate
    from harness.commands import measure as measure_cmd
    if gated:
        return replace(score(ctx, row, want), first=score(ctx, {**row, "lane": repo_gate.GATE}, want))
    name = row.get("name", "")
    lane = measure_cmd.lane_for(row, want)
    evs = evidence(ctx, name, lane)
    prior, source = method_prior(ctx, name, lane)
    mean, sd = posterior(evs, prior)
    effect = power.effect_for(lane)
    key = (name, lane)
    if key not in ctx.costs:
        try:
            ctx.costs[key] = minutes(ctx.conn, row, lane)
        except (*_STORE_ERRORS, ValueError, OSError) as exc:
            ctx.costs[key] = (None, f"pricing failed: {exc}")
    mins, why = ctx.costs[key]
    return Gain(name, lane, mean, sd, effect, expected_gain(mean, sd, effect), mins, tuple(evs), why,
                posterior=screen_posterior(ctx, name, lane, effect), prior=source)


def order(conn, rows, want: str = "", before: float | None = None, ctx: Context | None = None,
          gated=None) -> tuple[list, list]:
    """Rows with a paired screen by its posterior, then the rest and any tie by gain per GPU-minute, unpriced last; ties keep their order. Returns (rows, gains). #2166."""
    rows = list(rows)
    ctx = ctx or context(conn, before)
    gains = [score(ctx, r, want, bool(gated and gated(r))) for r in rows]
    at = sorted(range(len(rows)), key=lambda i: (gains[i].posterior is None, -(gains[i].posterior or 0.0),
                                                 gains[i].key is None, -(gains[i].key or 0.0), i))
    return [rows[i] for i in at], [gains[i] for i in at]
