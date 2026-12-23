"""What measuring one model costs: weights on disk, fetch minutes, GPU minutes, against ceilings a strong prior or the owner lifts (#2576)."""
from __future__ import annotations

import os
import sqlite3
import statistics
from dataclasses import dataclass, replace

GIB = 1024 ** 3
#: Weights on disk above which a model is measured only with a strong prior or an owner request; measure_model_max_gb.
MAX_GB = 40.0
#: Fetch plus GPU minutes above which the same holds; measure_model_max_min.
MAX_MIN = 1200.0
#: Screen posterior (P it beats the incumbent by the adopt effect) at or above which a model is a strong prior; measure_model_strong_posterior.
STRONG_POSTERIOR = 0.8
#: Bytes a second a fetch is taken to run at when the store holds no finished fetch to measure it by.
FETCH_BPS = 50e6
#: Names, comma separated, the owner has asked to have measured whatever they cost.
OWNER_ENV = "SOH_MEASURE_OWNER_MODELS"
_STORE_ERRORS = (AttributeError, sqlite3.Error, KeyError, TypeError)


@dataclass(frozen=True)
class Cost:
    name: str
    size_gb: float | None
    fetch_min: float
    gpu_min: float | None
    #: Which ceiling the model is over, "" under both.
    over: str = ""
    #: The knobs of the ceilings it is over.
    knobs: tuple = ()
    #: Why an over-ceiling model is measured anyway: "strong prior ..." or "owner request"; "" if nothing lifts it.
    lifted: str = ""
    #: Why the weights' size could not be read, "" when it was read or the listing holds none.
    unread: str = ""

    @property
    def minutes(self) -> float:
        return self.fetch_min + (self.gpu_min or 0.0)

    @property
    def refused(self) -> bool:
        return bool(self.over) and not self.lifted

    def line(self) -> str:
        size = f"{self.size_gb:.0f} GB" if self.size_gb else (f"size unreadable ({self.unread})" if self.unread else "size unknown")
        gpu = f"{self.gpu_min:.0f}" if self.gpu_min else "unpriced"
        return f"{self.name}: {size}, fetch {self.fetch_min:.0f} min, GPU {gpu} min"


def owner_asked(name: str, conn=None, also=()) -> bool:
    """Whether the owner named `name` (or one of `also`) for measuring whatever it costs: by env, `soh owner-ask`, or `soh discover --request`."""
    wanted = {name, *also}
    if wanted & {n.strip() for n in os.environ.get(OWNER_ENV, "").split(",") if n.strip()}:
        return True
    if conn is None:
        return False
    from harness import owner_ask, owner_request
    try:
        return bool(wanted & (owner_ask.names(conn) | owner_request.names(conn)))
    except _STORE_ERRORS:
        return False


def size_gb(conn, name: str) -> float | None:
    """Weights the registry listing sized for `name`, in GB; None when the listing holds none; a failed read raises."""
    got = conn.execute("SELECT size_bytes FROM proposals WHERE name = ? OR resolved = ? ORDER BY id LIMIT 1", (name, name)).fetchone()
    size = int((got[0] if got else 0) or 0)
    return size / GIB if size > 0 else None


def fetched(conn, name: str) -> bool:
    """Whether a complete download of `name` is on this machine's disk, so its fetch is not still to pay for."""
    from harness import machine_scope
    try:
        here, args = machine_scope.here(conn, "downloads.mine", "d.machine_id")
        got = conn.execute("SELECT 1 FROM downloads d JOIN proposals p ON p.id = d.proposal_id WHERE (p.name = ? OR p.resolved = ?) "
                           f"AND d.complete = 1 AND d.state <> 'removed' AND {here} LIMIT 1", (name, name, *args)).fetchone()
    except _STORE_ERRORS:
        return False
    return got is not None


def fetch_bps(conn) -> float:
    """Bytes a second the last finished fetches ran at (median), FETCH_BPS when the store holds none."""
    from harness import machine_scope
    try:
        here, args = machine_scope.here(conn, "downloads.mine")
        rows = conn.execute("SELECT bytes, started_at, finished_at FROM downloads WHERE origin = 'fetch' AND bytes > 0 "
                            f"AND finished_at > started_at AND state <> 'removed' AND {here} ORDER BY id DESC LIMIT 50", args).fetchall()
    except _STORE_ERRORS:
        return FETCH_BPS
    rates = [r[0] / (r[2] - r[1]) for r in rows if r[1] is not None and r[2] is not None]
    return statistics.median(rates) if rates else FETCH_BPS


def weigh(conn, name: str, gpu_min: float | None, posterior: float | None = None, rate: float | None = None,
          fetch_it: bool = True, also=(), gpu_bound: bool = False) -> Cost:
    """`name`'s size, fetch minutes (none once fetched, or when `fetch_it` is off) and GPU minutes, which ceiling it is over, and what lifts that."""
    unread = ""
    try:
        gb = size_gb(conn, name)
    except _STORE_ERRORS as exc:
        gb, unread = None, f"{type(exc).__name__}: {exc}"[:120]
    rate = fetch_bps(conn) if rate is None else rate
    fetch = 0.0 if gb is None or not fetch_it or fetched(conn, name) else gb * GIB / max(rate, 1.0) / 60.0
    over, knobs = [], []
    if gb is not None and gb > MAX_GB:
        over.append(f"{gb:.0f} GB on disk, over the {MAX_GB:g} GB ceiling")
        knobs.append("measure_model_max_gb")
    if fetch + (0.0 if gpu_bound else (gpu_min or 0.0)) > MAX_MIN:
        over.append(f"{fetch + (gpu_min or 0.0):.0f} min of fetch and GPU, over the {MAX_MIN:g} min ceiling")
        knobs.append("measure_model_max_min")
    lifted = ""
    if over and owner_asked(name, conn, also):
        lifted = "owner request"
    elif over and posterior is not None and posterior >= STRONG_POSTERIOR:
        lifted = f"strong prior, screen posterior {posterior:.2f}"
    return Cost(name, gb, fetch, gpu_min, "; ".join(over), tuple(knobs), lifted, unread)


def weigh_spec(conn, spec: str, gpu_min: float | None, posterior: float | None = None, rate: float | None = None,
               bounded: bool = False) -> Cost:
    """`weigh` for a queue row's spec: a method or harness is sized by the base it runs on and priced by its own GPU minutes, unless they are only a whole-budget bound (`bounded`). #2584."""
    from harness import methods
    base = methods.base_of(spec)
    if not base:
        return weigh(conn, spec, gpu_min, posterior, rate)
    repo = methods.weights_of(spec)
    sized = repo or base.partition(",")[0].strip().partition(":")[2] or base
    return replace(weigh(conn, sized, gpu_min, posterior, rate, fetch_it=bool(repo), also=(spec, base), gpu_bound=bounded), name=spec)


def record_refused(conn, refused: list, kept: int, what: str = "model(s)") -> None:
    """A cut for each ceiling that left a candidate in the queue, and one for the prior too weak to lift them."""
    from harness import cuts
    what += " over a cost ceiling and not lifted, left in the queue"
    gb = [c for c in refused if "measure_model_max_gb" in c.knobs]
    mins = [c for c in refused if "measure_model_max_min" in c.knobs]
    if gb:
        cuts.cut("measure_model_max_gb", f"{len(gb)} {what}", value=MAX_GB, kept=kept, dropped=len(gb), conn=conn)
    if mins:
        cuts.cut("measure_model_max_min", f"{len(mins)} {what}", value=MAX_MIN, kept=kept, dropped=len(mins), conn=conn)
    if refused:
        cuts.cut("measure_model_strong_posterior", f"{len(refused)} {what}", value=STRONG_POSTERIOR, kept=kept, dropped=len(refused), conn=conn)
