"""A reserved share of each cycle's measure budget for non-model candidates, handed back to models when unused (#2511)."""
from __future__ import annotations

from dataclasses import dataclass, field

from harness import cuts, harnesses, methods, power

#: Share of a cycle's measure window held for candidates that are not models; measure_nonmodel_share.
SHARE = 0.25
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
    """Where one queue's share went: the rows held at the head, the non-model rows left to compete, what came back."""
    queue: list
    window_s: float
    share: float
    reserved: list = field(default_factory=list)
    passed: list = field(default_factory=list)
    unused_s: float = 0.0

    def lines(self) -> list[str]:
        """What the reserved slots hold, what is left to compete, and what goes back to models."""
        budget = self.window_s * self.share
        head = (f"nonmodel share: {self.share:g} of {self.window_s / 60:.0f} min measure window = {budget / 60:.0f} min "
                f"({KNOB})")
        if not self.reserved and not self.passed:
            return [f"{head}: no non-model candidate queued, all of it returns to models"]
        out = [head]
        out += [f"  reserved: {r.get('name', '')} ({kind}, {s / 60:.0f} min)" for r, kind, s in self.reserved]
        if self.unused_s > 0:
            out.append(f"  returned to models: {self.unused_s / 60:.0f} min of the share unused")
        out += [f"  passed over, share spent: {r.get('name', '')} ({kind}), competes with models by its own key"
                for r, kind in self.passed]
        return out


def reserve(rows: list[dict], window_s: float, spend, share: float | None = None, conn=None) -> Plan:
    """The non-model rows, in their order, take the head of `rows` until `share` of `window_s` is spent; `spend(row)` is its minutes.

    A row starts while any of the share is left and spends at most one budget slice; the rest keep their place, and a share
    nothing fills is spent on models, so the queue is never shorter than it was.
    """
    share = min(max(SHARE if share is None else float(share), 0.0), 1.0)
    window_s = max(float(window_s), 0.0)
    left, slice_s = share * window_s, power.BUDGET_MIN * 60
    reserved, passed = [], []
    for row in rows:
        kind = kind_of(row)
        if not kind:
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
    taken = {id(r) for r, _, _ in reserved}
    queue = [r for r, _, _ in reserved] + [r for r in rows if id(r) not in taken]
    return Plan(queue, window_s, share, reserved, passed, max(left, 0.0))
