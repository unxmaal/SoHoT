"""A check that halts work halts on two independent readings that agree; one bad reading alone alerts and does not halt. #2577."""
from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass

#: The monit alert kind a disagreement is sent under; it only warns.
ALERT_KIND = "readings-disagree"
#: Seconds between alerts for one gate whose readings keep disagreeing.
REALERT_S = 6 * 3600.0
STATE = "agree-alerts.json"
#: Memory available below this many GB (free, inactive, speculative, purgeable) agrees that memory is short.
LOW_AVAILABLE_GB = 6.0

CONVERTED, TWO, SINGLE, FOLLOW_UP, OWNED = "converted", "two", "single", "follow-up", "owned"
#: Issue owning the gates this module's census lists but does not convert.
DISK_OWNER = "#2575"


@dataclass(frozen=True)
class Reading:
    measure: str
    #: True: this reading says halt. False: it says go. None: it could not be read.
    bad: bool | None
    said: str


@dataclass(frozen=True)
class Call:
    gate: str
    halt: bool
    disagree: bool
    first: Reading
    second: Reading

    @property
    def why(self) -> str:
        a, b = self.first, self.second
        both = f"{a.measure} says {a.said}; {b.measure} says {b.said}"
        if self.disagree:
            return f"readings disagree, not halting: {both}"
        if self.halt and (a.bad is None or b.bad is None):
            return f"{both} (one reading unreadable, the other decides)"
        return both


def decide(gate: str, first: Reading, second: Reading) -> Call:
    """Halt when both readings say so; one saying go against one saying halt is a disagreement; an unreadable one defers to the other."""
    bad = (first.bad, second.bad)
    if True in bad and False in bad:
        return Call(gate, False, True, first, second)
    return Call(gate, True in bad, False, first, second)


def memory_pressure(p) -> Call:
    """Memory is short when the kernel's pressure level is past normal and vm_stat's available memory is under LOW_AVAILABLE_GB."""
    level, avail = getattr(p, "level", None), getattr(p, "available_gb", None)
    call = _memory_call(p, level, avail)
    if call.disagree and avail is not None and avail >= LOW_AVAILABLE_GB:
        from harness import cuts
        cuts.cut("agree_low_available_gb", "memory pressure past normal not halting: memory available", kept=1)
    return call


def _memory_call(p, level, avail) -> Call:
    return decide("memory_pressure",
                  Reading("kern.memorystatus_vm_pressure_level", None if level is None else bool(p.alarming),
                          f"level {level}"),
                  Reading("vm_stat free+inactive", None if avail is None else avail < LOW_AVAILABLE_GB,
                          f"{avail} GB available against {LOW_AVAILABLE_GB:g}"))


def served_lanes(rows: int | None, reached: int | None) -> Call:
    """A client is served when the gateway logged requests and some of them reached a model."""
    return decide("served_lanes",
                  Reading("gateway request rows", None if rows is None else rows > 0, f"{rows} client request(s)"),
                  Reading("requests that reached a model", None if reached is None else reached > 0,
                          f"{reached} routed to a model"))


def swapping(per_min: float | None, limit: float, level: int | None) -> Call:
    """A job is in memory trouble from swapping when the swap-out rate is over its limit and the pressure level is past normal."""
    from harness import pressure
    first = Reading("swap-outs per minute", None if per_min is None else per_min > limit,
                    f"{per_min if per_min is None else round(per_min)} against {limit:g}")
    second = Reading("kern.memorystatus_vm_pressure_level",
                     level > pressure.NORMAL if isinstance(level, int) else None, f"level {level}")
    call = decide("swapping", first, second)
    # Pressure past normal with no swapping is the warn criteria's to judge, not a disagreement about swapping.
    return call if first.bad else Call("swapping", False, False, first, second)


def _state_path():
    from harness import paths
    return paths.home() / STATE


def _due(key: str, now: float) -> bool:
    from harness import atomic_file
    path = _state_path()
    try:
        seen = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}
    if not isinstance(seen, dict):
        seen = {}
    if 0 <= now - float(seen.get(key, 0.0) or 0.0) < REALERT_S:
        return False
    seen[key] = now
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{STATE}.tmp")
        tmp.write_text(json.dumps(seen, sort_keys=True), encoding="utf-8")
        atomic_file.replace(tmp, path)
    return True


def _send(gate: str, text: str) -> None:
    from harness import monitor
    monitor.alert(ALERT_KIND, {"MONIT_SERVICE": gate, "MONIT_EVENT": "disagree", "MONIT_DESCRIPTION": text})


#: Replaced by the tests; the alert a disagreement raises.
send = _send
_told: dict[str, float] = {}


def report(call: Call, where: str = "", now: float | None = None) -> bool:
    """Alert, naming both readings, when `call` is a disagreement not alerted in REALERT_S; True when it alerted."""
    if not call.disagree:
        return False
    now = time.time() if now is None else now
    key = f"{where or call.gate}:{call.first.measure}|{call.second.measure}"
    if 0 <= now - _told.get(key, 0.0) < REALERT_S:
        return False
    _told[key] = now
    with contextlib.suppress(Exception):
        if _due(key, now):
            send(where or call.gate, f"{where or call.gate}: {call.why}")
            return True
    return False


@dataclass(frozen=True)
class Gate:
    """One check that halts or refuses work, and what its second reading is, or why it has none."""
    id: str
    #: "path:function" holding the halt, or the issue's name for it when another agent owns it.
    where: str
    reads: str
    status: str
    #: The independent measure of the same condition; empty when the gate is SINGLE or OWNED.
    second: str = ""
    #: Why a SINGLE gate halts on one reading.
    reason: str = ""
    #: Returns of `where` that close the gate and belong to this entry; the lint test counts them in the source.
    exits: int = 0


OWNER_DECISION = "an owner's explicit order, not a measurement: there is no reading to double"

GATES = (
    Gate("contention:memory_pressure", "harness/contention.py:verdict", "kern.memorystatus_vm_pressure_level", CONVERTED,
         "vm_stat free+inactive under LOW_AVAILABLE_GB", exits=1),
    Gate("contention:served_lanes", "harness/contention.py:verdict", "gateway request rows in the last contention_idle s",
         CONVERTED, "the same rows narrowed to requests that reached a model (not refused before routing)", exits=1),
    Gate("contention:owner_hold", "harness/contention.py:verdict", "the owner's gpu hold (soh gate hold)", SINGLE,
         reason=OWNER_DECISION, exits=1),
    Gate("contention:capacity", "harness/contention.py:verdict", "serving's capacity.json leftover", FOLLOW_UP,
         "vm_stat available memory against the bytes serving holds", exits=1),
    Gate("contention:no_store", "harness/contention.py:verdict", "the store's gateway_requests", SINGLE,
         reason="with no store the served lanes cannot be read at all; a GPU job started blind could load under a client",
         exits=1),
    Gate("queue:memory_pressure", "harness/workqueue.py:gate", "kern.memorystatus_vm_pressure_level", CONVERTED,
         "vm_stat free+inactive under LOW_AVAILABLE_GB"),
    Gate("queue:pause", "harness/workqueue.py:gate", "the queue pause flag, owner or deploy hold", SINGLE,
         reason=OWNER_DECISION, exits=1),
    Gate("queue:serving_lease", "harness/workqueue.py:gate", "serve_lease.held()", SINGLE,
         reason="protects serving: a job started under a delegation loads a model beside it (#1556)", exits=1),
    Gate("queue:weights_volume", "harness/workqueue.py:gate", "the weights path's parent directory exists", SINGLE,
         reason="a direct existence check of the thing a job opens first; a job started without it fails its first load",
         exits=1),
    Gate("queue:admission", "harness/workqueue.py:_admitted", "vm_stat available memory against a job's need", SINGLE,
         reason="protects serving and the machine from an out-of-memory start; it is a fit calculation, KB #335"),
    Gate("deploy:paused", "harness/deploy.py:paused", "the deploy pause flag", SINGLE, reason=OWNER_DECISION),
    Gate("deploy:guard", "harness/deploy_guard.py:judge", "the local-gate commit status on the sha or its pull request",
         FOLLOW_UP, "a local verdict record merge_gate writes by tree when it posts a final status"),
    Gate("hold:owner", "harness/hold.py:held", "the owner's benchmark and gpu holds", SINGLE, reason=OWNER_DECISION),
    Gate("store:refused", "harness/exclusive.py:refuse", "the store's refusal of this writer", SINGLE,
         reason="protects the store's integrity: a writer the store refuses must not write"),
    Gate("watchdog:contention", "harness/watchdog.py:_contention", "gateway request rows since the job started", CONVERTED,
         "the same rows narrowed to requests that reached a model"),
    Gate("watchdog:memory", "harness/watchdog.py:_memory", "swap-outs per minute, or pressure level critical", CONVERTED,
         "kern.memorystatus_vm_pressure_level past normal; critical pressure alone still halts"),
    Gate("watchdog:memory_sustained", "harness/watchdog.py:_sustained", "memory at warn for several wakes", CONVERTED,
         "vm_stat free+inactive under LOW_AVAILABLE_GB"),
    Gate("watchdog:memory_stuck", "harness/watchdog.py:_sustained", "memory at warn for several wakes", CONVERTED,
         "vm_stat free+inactive under LOW_AVAILABLE_GB"),
    Gate("watchdog:overrun", "harness/watchdog.py:_over_plan", "observed against planned seconds per case, and the stall",
         TWO, "no case finished for a stall: the stop needs both"),
    Gate("watchdog:too_slow", "harness/watchdog.py:_over_plan", "observed against planned seconds per case, and the projection",
         TWO, "the rest at the observed rate ends past the ceiling: the stop needs both"),
    Gate("watchdog:no_progress", "harness/watchdog.py:_no_progress", "seconds since the run's last finished case", FOLLOW_UP,
         "the run process's CPU time still advancing"),
    Gate("watchdog:long_run", "harness/watchdog.py:_long_run", "elapsed seconds against the kind's limit", FOLLOW_UP,
         "the run's finished cases still advancing"),
    Gate("watchdog:orphan", "harness/watchdog.py:_orphan", "the process's sweep, worker or queue row is gone", FOLLOW_UP,
         "the process still writing to its run directory"),
    Gate("disk:queue_pause", "harness/monitor.py:pause_all", "df free space on the data volume", OWNED, reason=DISK_OWNER),
    Gate("disk:lift", "harness/queue_hold.py:lift", "df free space on the data volume", OWNED, reason=DISK_OWNER),
    Gate("disk:fetch_floor", "harness/fetching.py:no_room", "df free space against the fetch floor", OWNED, reason=DISK_OWNER),
    Gate("disk:client_floor", "harness/disk_clients.py:refuse_below_floor", "df free space against the floor", OWNED,
         reason=DISK_OWNER),
    Gate("disk:alerts", "harness/monitor.py:alert", "df free space on the data volume", OWNED, reason=DISK_OWNER),
)
BY_ID = {g.id: g for g in GATES}

#: Watchdog actions that halt work; a criterion whose action or escalation is one needs a `watchdog:<id>` gate.
HALTING_ACTIONS = ("pause", "stop", "reap")


def problems() -> list[str]:
    """What is wrong with the census itself: a gate with neither a second reading nor a reason, or a duplicate."""
    out, seen = [], set()
    for g in GATES:
        if g.id in seen:
            out.append(f"{g.id} is listed twice")
        seen.add(g.id)
        if g.status not in (CONVERTED, TWO, SINGLE, FOLLOW_UP, OWNED):
            out.append(f"{g.id} has the unknown status {g.status!r}")
        if g.status in (CONVERTED, TWO, FOLLOW_UP) and not g.second:
            out.append(f"{g.id} names no second reading")
        if g.status in (SINGLE, OWNED) and not g.reason:
            out.append(f"{g.id} halts on one reading and gives no reason")
    return out
