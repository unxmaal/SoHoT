"""The majority of each cycle's measure window for non-model candidates; models get the rest, capped, and no unused share (#2511, #2576)."""
from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from harness import cuts, harnesses, methods, model_cost, power

#: Share of a cycle's measure window held for candidates that are not models; models are capped at the rest; measure_nonmodel_share.
SHARE = 0.75
KNOB = "measure_nonmodel_share"

#: kind -> predicate over a queue row; a new non-model kind declares itself here and joins the share.
KINDS: dict = {}


def declare(kind: str, predicate) -> None:
    """Name a non-model candidate kind by the predicate that picks its rows out of the queue; a second declaration replaces the first."""
    KINDS[kind] = predicate


def kind_of(row: dict) -> str:
    """The declared non-model kind of `row`, or "" for a model."""
    for kind, predicate in KINDS.items():
        if predicate(row):
            return kind
    return ""


declare("harness", lambda row: harnesses.of(row.get("name", "")) is not None)
declare("method", lambda row: methods.is_method(row.get("name", "")))


@dataclass
class Plan:
    """Where one queue's window went: non-model rows held at the head, models kept inside their cap, refused or past it."""
    queue: list
    window_s: float
    share: float
    reserved: list = field(default_factory=list)
    passed: list = field(default_factory=list)
    unused_s: float = 0.0
    capped: bool = False
    models: list = field(default_factory=list)
    refused: list = field(default_factory=list)
    past_cap: list = field(default_factory=list)
    refused_nonmodel: list = field(default_factory=list)

    def lines(self) -> list[str]:
        """What the reserved slots hold, what is left to compete, what the model cap kept and cut, what goes back to models."""
        budget = self.window_s * self.share
        head = (f"nonmodel share: {self.share:g} of {self.window_s / 60:.0f} min measure window = {budget / 60:.0f} min "
                f"({KNOB})")
        out = [head]
        if not self.reserved and not self.passed:
            out[0] += ": no non-model candidate queued, " + ("its time stays idle and models keep to their cap" if self.capped
                                                             else "all of it returns to models")
        out += [f"  reserved: {r.get('name', '')} ({kind}, {s / 60:.0f} min)" for r, kind, s in self.reserved]
        if self.unused_s > 0 and self.reserved:
            out.append(f"  {'left idle' if self.capped else 'returned to models'}: {self.unused_s / 60:.0f} min of the share unused")
        out += [f"  {kind_of(r)} refused: {c.line()}; {c.over}; needs a strong prior or an owner ask (soh owner-ask)" for r, c in self.refused_nonmodel]
        out += [f"  passed over, share spent: {r.get('name', '')} ({kind}), "
                f"{'follows the reserved rows, ahead of models' if self.capped else 'competes with models by its own key'}"
                for r, kind in self.passed]
        if self.capped:
            cap = self.window_s - budget
            out.append(f"  model cap: {cap / 60:.0f} min of the window; {len(self.models)} kept, "
                       f"{len(self.past_cap)} past the cap, {len(self.refused)} over a cost ceiling")
            out += [f"  model kept: {r.get('name', '')} ({s / 60:.0f} min)" + (f", {c.lifted}" if c is not None and c.lifted else "")
                    for r, s, c in self.models]
            out += [f"  model refused: {c.line()}; {c.over}; needs a strong prior or an owner request" for _, c in self.refused]
            out += [f"  model past the cap, waits: {r.get('name', '')}" for r in self.past_cap]
        return out


def reserve(rows: list[dict], window_s: float, spend, share: float | None = None, conn=None, cap: bool = True,
            weigh=None, exempt=()) -> Plan:
    """The non-model rows, in their order, take the head of `rows` until `share` of `window_s` is spent; `spend(row)` is its minutes.

    A row starts while any of the share is left and spends at most one budget slice; the rest of the non-model rows follow
    it. With `cap`, a model starts only while some of the rest of the window is left, a share nothing fills stays idle, and a model `weigh(row)` finds
    over a cost ceiling is refused; names in `exempt` (paused runs) are kept. Without it, or at share 0, unused share goes back to models.
    """
    share = min(max(SHARE if share is None else float(share), 0.0), 1.0)
    window_s = max(float(window_s), 0.0)
    left, slice_s = share * window_s, power.BUDGET_MIN * 60
    reserved, passed, refused_nonmodel = [], [], []
    for row in rows:
        kind = kind_of(row)
        if not kind:
            continue
        cost = weigh(row) if cap and share > 0 and weigh is not None else None
        if cost is not None and cost.refused and row.get("name", "") not in exempt:
            refused_nonmodel.append((row, cost))
            continue
        if left <= 0:
            passed.append((row, kind))
            continue
        mins = spend(row)
        got = min(slice_s, mins * 60 if mins else slice_s, left)
        left -= got
        reserved.append((row, kind, got))
    if passed and conn is not None:
        cuts.cut("measure_nonmodel_share", f"{len(passed)} non-model row(s) passed over for lack of share, left in the queue", value=share,
                 kept=len(reserved), dropped=len(passed), conn=conn)
    if refused_nonmodel and conn is not None:
        model_cost.record_refused(conn, [c for _, c in refused_nonmodel], len(reserved), "non-model row(s)")
    taken = {id(r) for r, _, _ in reserved} | {id(r) for r, _ in refused_nonmodel}
    if not cap or share <= 0:
        queue = [r for r, _, _ in reserved] + [r for r in rows if id(r) not in taken]
        return Plan(queue, window_s, share, reserved, passed, max(left, 0.0))
    plan = Plan([], window_s, share, reserved, passed, max(left, 0.0), capped=True, refused_nonmodel=refused_nonmodel)
    model_left = (1.0 - share) * window_s
    for row in rows:
        if id(row) in taken or kind_of(row):
            continue
        cost = weigh(row) if weigh is not None else None
        kept = row.get("name", "") in exempt
        if cost is not None and cost.refused and not kept:
            plan.refused.append((row, cost))
        else:
            mins = spend(row)
            got = min(slice_s, mins * 60 if mins else slice_s) + (cost.fetch_min * 60 if cost is not None else 0.0)
            if model_left <= 0 and not kept:
                plan.past_cap.append(row)
                continue
            model_left -= got
            plan.models.append((row, got, cost))
    if plan.refused and conn is not None:
        model_cost.record_refused(conn, [c for _, c in plan.refused], len(plan.models))
    if plan.past_cap and conn is not None:
        cuts.cut("measure_nonmodel_share", f"{len(plan.past_cap)} model(s) past the model cap, left in the queue", value=share,
                 kept=len(plan.models), dropped=len(plan.past_cap), conn=conn)
    plan.queue = ([r for r, _, _ in reserved] + [r for r, _ in passed] + [r for r, _, _ in plan.models])
    return plan


@dataclass
class Split:
    """Seconds one cycle's measurements took, by candidate kind, so the bias is checkable from the job log (#2576)."""
    seconds: dict = field(default_factory=dict)

    def add(self, row: dict, seconds: float) -> None:
        kind = kind_of(row) or "model"
        self.seconds[kind] = self.seconds.get(kind, 0.0) + max(float(seconds), 0.0)

    def nonmodel(self) -> float:
        total = sum(self.seconds.values())
        return sum(v for k, v in self.seconds.items() if k != "model") / total if total else 0.0

    def line(self, share: float | None = None, scope: str = "this cycle") -> str:
        share = SHARE if share is None else share
        total = sum(self.seconds.values())
        head = "measure split achieved" if scope == "this cycle" else f"measure split achieved {scope}"
        if not total:
            return f"{head}: nothing measured {scope} (non-model target {share:.0%}, {KNOB})"
        parts = ", ".join(f"{k} {v / 60:.0f} min ({v / total:.0%})" for k, v in sorted(self.seconds.items(), key=lambda kv: -kv[1]))
        return f"{head}: {parts}; non-model {self.nonmodel():.0%} against the {share:.0%} target ({KNOB})"


#: meta key prefix of the seconds a night's measurements took, one row per night and kind.
NIGHT_KEY = "measure_split:"
#: Hours a night's label trails the clock, so one night from evening to morning is one label.
NIGHT_SHIFT_H = 12


def night_of(ts: float) -> str:
    """The local date a night is filed under: the clock `NIGHT_SHIFT_H` hours back, so 23:00 and 07:00 share a label."""
    return (datetime.datetime.fromtimestamp(ts) - datetime.timedelta(hours=NIGHT_SHIFT_H)).date().isoformat()


def record_night(conn, split: "Split", ts: float) -> tuple[str, "Split"]:
    """Add this cycle's seconds to its night's total in the store; the night's label and the running split across queue jobs. #2584."""
    night = night_of(ts)
    total = Split()
    for kind, seconds in split.seconds.items():
        key = f"{NIGHT_KEY}{night}:{kind}"
        got = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, repr(float(got[0] if got else 0.0) + seconds)))
    conn.commit()
    for key, value in conn.execute("SELECT key, value FROM meta WHERE key LIKE ?", (f"{NIGHT_KEY}{night}:%",)):
        total.seconds[key.rpartition(":")[2]] = float(value)
    return night, total
