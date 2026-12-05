"""Per-lane dev/holdout split, and when a lane's holdout is saturated. #479.

Anything that adapts to failures (the screen, prompt or sampling tweaks, a
repair loop being tuned) sees only dev; the adopt gate decides on holdout and
reports dev beside it. A case's side comes from its content digest, so an
unchanged case keeps its side and an edited one is drawn again.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
from threading import local as _Local
from dataclasses import dataclass
from pathlib import Path

#: Bump when the assignment rule changes; recorded on every run and verdict.
VERSION = "1"
FRACTION = 0.3
MIN_HOLDOUT = 3
MIN_DEV = 3
#: An incumbent passing at least this share of holdout leaves nothing to separate.
SATURATED = 0.95
SIDES = ("all", "dev", "holdout")
#: Case folders that are a split of their own: in neither dev nor holdout, run with --split real. #2289.
SEPARATE = ("real_work",)
REAL = "real"
#: Every case, the separate folders included. #2289.
ALL_REAL = "all+real"
#: Lanes whose holdout caps one case family's share; the excess goes to dev, never the reverse. #671.
FAMILY_CAPPED = ("decide",)
#: The largest share of a capped lane's holdout one family may hold. #671.
FAMILY_SHARE = 0.5


@dataclass(frozen=True)
class Split:
    lane: str
    dev: tuple
    holdout: tuple
    too_small: bool
    version: str = VERSION
    real: tuple = ()

    def side(self, case_id: str) -> str:
        """'holdout', 'dev', 'real' or '' for a case id, with or without its #repeat."""
        base = base_id(case_id)
        if base in self.real:
            return REAL
        if base in self.holdout:
            return "holdout"
        return "dev" if base in self.dev else ""

    @property
    def caveat(self) -> str:
        if not self.too_small:
            return ""
        return (f"the {self.lane} lane is too small to split "
                f"({len(self.holdout)} cases, needs "
                f"{MIN_HOLDOUT + MIN_DEV}), so it was decided on all cases")

    def as_dict(self) -> dict:
        got = {"lane": self.lane, "version": self.version,
               "too_small": self.too_small, "dev": list(self.dev),
               "holdout": list(self.holdout)}
        return {**got, "real": list(self.real)} if self.real else got


def base_id(case_id: str) -> str:
    return str(case_id or "").split("#", 1)[0]


def family(case_id: str) -> str:
    """A case id without its last part: check-squad2-56de -> check-squad2."""
    return base_id(case_id).rsplit("-", 1)[0]


def _capped(lane: str) -> bool:
    return (lane or "").strip().lower() in FAMILY_CAPPED


def _draw(case) -> float:
    from evals.core import case_digest
    h = hashlib.sha256(f"{VERSION}\0{case_digest(case)}".encode("utf-8"))
    return int(h.hexdigest()[:12], 16) / 16 ** 12


def task_of(case) -> str:
    """The task a history case belongs to (params.fix), "" for a case that stands alone."""
    from evals.importers.history import VARIANTS
    params = getattr(case, "params", None) or {}
    return str(params["fix"]) if params.get("fix") and params.get("variant") in (*VARIANTS, "request") else ""


def version(lane: str) -> str:
    """The assignment version a lane's split records: a task-split lane adds the frozen task seed. #995."""
    from evals.importers import history
    if (lane or "").strip().lower() == history.LANE:
        return f"{VERSION}+tasks-{history.SPLIT_SEED}"
    return f"{VERSION}+family-{FAMILY_SHARE}" if _capped(lane) else VERSION


def _cap(held: list) -> tuple[list, list]:
    """(kept, moved): each family keeps its lowest draws, at most the count that holds every family to FAMILY_SHARE. #671."""
    by: dict[str, list] = {}
    for cid in held:
        by.setdefault(family(cid), []).append(cid)
    if len(by) < 2:
        return list(held), []
    counts = sorted(len(v) for v in by.values())
    top = counts[-1]
    while top > 1 and top > FAMILY_SHARE * sum(min(c, top) for c in counts):
        top -= 1
    keep = {cid for ids in by.values() for cid in ids[:top]}
    return [c for c in held if c in keep], [c for c in held if c not in keep]


def _unsplit(lane: str, short_holdout: bool) -> None:
    from harness import cuts
    split_knob = "harness/holdout.py:MIN_HOLDOUT" if short_holdout else "harness/holdout.py:MIN_DEV"
    cuts.cut(split_knob, f"{lane}: too few cases to split, decided on all of them", kept=0, dropped=1)


def _assign_tasks(lane: str, cases) -> Split:
    """A task's variants share one side, frozen by the manifest's seed; a lone case draws as any other. #995."""
    from evals.importers import history
    sides = {c.id: (history.side_of(task_of(c)) if task_of(c) else
                    "holdout" if _draw(c) < FRACTION else "dev") for c in cases}
    hold = tuple(sorted(k for k, v in sides.items() if v == "holdout"))
    dev = tuple(sorted(k for k, v in sides.items() if v == "dev"))
    if len(hold) < MIN_HOLDOUT or len(dev) < MIN_DEV:
        _unsplit(lane, len(hold) < MIN_HOLDOUT)
        every = tuple(sorted(sides))
        return Split(lane, every, every, True, version(lane))
    return Split(lane, dev, hold, False, version(lane))


def separate(case) -> bool:
    """A case from a folder that is its own split; it never counts toward dev or holdout. #2289."""
    return Path(getattr(case, "source", None) or "").parent.name in SEPARATE


def assign(lane: str, cases) -> Split:
    """Holdout is every case drawing under FRACTION, floored at MIN_HOLDOUT; history tasks split whole; SEPARATE folders stand apart."""
    cases = list(cases)
    apart = tuple(sorted(c.id for c in cases if separate(c)))
    if apart:
        import dataclasses
        return dataclasses.replace(assign(lane, [c for c in cases if not separate(c)]), real=apart)
    if any(task_of(c) for c in cases):
        return _assign_tasks(lane, cases)
    drawn = sorted(((_draw(c), c.id) for c in cases), key=lambda t: (t[0], t[1]))
    ids = [cid for _, cid in drawn]
    if len(ids) < MIN_HOLDOUT + MIN_DEV:
        if ids:
            _unsplit(lane, len(ids) < MIN_HOLDOUT)
        return Split(lane, tuple(sorted(ids)), tuple(sorted(ids)), True, version(lane))
    n = sum(1 for d, _ in drawn if d < FRACTION)
    n = min(max(n, MIN_HOLDOUT), len(ids) - MIN_DEV)
    held, dev = ids[:n], ids[n:]
    if _capped(lane):
        held, moved = _cap(held)
        dev = dev + moved
    return Split(lane, tuple(sorted(dev)), tuple(sorted(held)), False, version(lane))


@functools.lru_cache(maxsize=8)
def _cases(root: str, private: bool, stamp: tuple) -> tuple:
    # Per root, so a new local root does not reload every shipped case. #720.
    from evals import core
    from evals.core import load_cases
    with core.case_index(root):
        return tuple(load_cases(root, private=private, listed=stamp))


def _stamp(root: Path) -> tuple:
    from evals.core import files, listing_index
    with listing_index(root):
        return tuple(files(root))


def listing(root) -> tuple:
    """files(root), from the stamp a pinned block already took when it holds this root, so a build stats each case file once. #2284."""
    from evals.core import files
    root = str(Path(root))
    for r, _, stamp in getattr(_pin, "roots", None) or ():
        if r == root:
            return stamp
    return tuple(files(root))


def shared_cases(root) -> tuple:
    """The shipped cases under `root`, the one load the splits hold, so a status build parses them once. #2284."""
    root = str(Path(root))
    for r, private, stamp in getattr(_pin, "roots", None) or ():
        if r == root and not private:
            return _cases(r, False, stamp)
    return _cases(root, False, _stamp(Path(root)))


@functools.lru_cache(maxsize=8)
def _splits(roots: tuple) -> dict:
    by: dict[str, list] = {}
    for root, private, stamp in roots:
        for c in _cases(root, private, stamp):
            by.setdefault(c.modality, []).append(c)
    return {lane: assign(lane, cases) for lane, cases in by.items()}


_pin = _Local()


@contextlib.contextmanager
def pinned():
    """Read the case roots' stamps once in this block: a status build asks for the splits dozens of times, each a stat of every case file. #2191."""
    if getattr(_pin, "roots", None) is not None:
        yield
        return
    _pin.roots = ()
    try:
        yield
    finally:
        _pin.roots = None


def _roots(root=None) -> tuple:
    if root is None and getattr(_pin, "roots", None):
        return _pin.roots
    got = _stamped(root)
    if root is None and getattr(_pin, "roots", None) == ():
        _pin.roots = got
    return got


def _stamped(root=None) -> tuple:
    from evals.core import local_root
    roots = [(Path(root) if root is not None else
              Path(__file__).resolve().parent.parent / "evals" / "cases", False)]
    if root is None and local_root().is_dir():
        roots.append((local_root(), True))
    # Keyed on every file's mtime, so an edited case is drawn again.
    return tuple((str(r), private, _stamp(r)) for r, private in roots)


def splits(root=None) -> dict:
    """lane -> the split of its shipped cases (evals/cases by default) plus local-only ones. #654."""
    return _splits(_roots(root))


def lane_cases(lane: str, root=None) -> list:
    """Every case of one lane, shipped and local-only, from the same per-root cache. #1358."""
    key = (lane or "").strip().lower()
    return [c for r, private, stamp in _roots(root) for c in _cases(r, private, stamp) if c.modality == key]


def for_lane(lane: str, root=None) -> Split:
    """The split of a lane's shipped cases (evals/cases by default)."""
    key = (lane or "").strip().lower()
    return splits(root).get(key) or Split(key, (), (), True)


def only(cases, side: str):
    """The cases on one side, splitting each lane among `cases` on its own."""
    if side == ALL_REAL:
        return cases
    if side == "all":
        return [c for c in cases if not separate(c)]
    if side not in (*SIDES, REAL):
        raise ValueError(f"unknown split {side!r}; known: {', '.join((*SIDES, REAL, ALL_REAL))}")
    by: dict[str, list] = {}
    for c in cases:
        by.setdefault(c.modality, []).append(c)
    keep = set()
    for lane, mine in by.items():
        keep |= set(getattr(assign(lane, mine), side))
    return [c for c in cases if c.id in keep]


def rows_on(rows, split: Split, side: str) -> list[dict]:
    return [r for r in rows or [] if split.side(r.get("case_id")) == side]


def saturated(score, metric: str = "") -> bool:
    """A holdout score at the ceiling: >= SATURATED, or <= 1 - SATURATED for a lower-is-better metric (wer). #479, #1267."""
    if score is None:
        return False
    from evals.core import direction_of
    if metric and direction_of(metric) == "lower":
        return score <= 1 - SATURATED
    return score >= SATURATED
