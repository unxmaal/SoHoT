"""adopted vs served per active lane: what the store adopted, what each MCP tool resolves, and the recorded reason they differ (#2334)."""
from __future__ import annotations

from harness import adoption_state as st, delegate, interactive, routes, serving_probe
from harness import lanes as lanes_mod

WINDOW = "a screen window is open: the pinned lane is answered by the cloud route"
SAME, EXPLAINED, UNEXPLAINED = "same", "explained", "UNEXPLAINED"


def fallback(lane: str, served: str, adopted: str | None = None) -> str:
    """The reason on record that `served` is not the lane's adopted model, "" when none is. Reads the plan, never the store."""
    pins = interactive.pinned()
    if served == routes.CLOUD and lane in pins and interactive.windowed():
        return WINDOW
    entry = pins.get(lane) or {}
    gone = entry.get(interactive.FELL_BACK_KEY)
    if gone and served == entry.get("served") and adopted in (None, gone):
        return str(entry.get("why") or f"{gone} is not pinned")
    return ""


def served_spec(lane: str) -> str:
    """The spec the lane's MCP tool answers with: its route's, for a lane delegate routes; else the one it loads."""
    try:
        return delegate.route(lane)[0] if lane in delegate.LANES else delegate.lane_model(lane)
    except ValueError as exc:
        return f"refused: {exc}"


def _same(lane: str, adopted: str, served: str) -> bool:
    pin = interactive.pinned().get(lane) or {}
    return served == adopted or (served == pin.get("served") and pin.get("spec") == adopted)


def rows(conn, lanes=None, typed: dict | None = None) -> list[dict]:
    """One row per active lane: the adoption state and spec, the spec served, and `verdict` same, explained or UNEXPLAINED."""
    lanes = serving_probe.active_lanes() if lanes is None else lanes
    got = st.table(conn, typed=typed)
    out = []
    for lane in lanes:
        want = got.get(lane)
        adopted = want.spec if want else ""
        served = served_spec(lane)
        pin = lanes_mod.follows(lane) or lane
        same = _same(pin, adopted, served)
        why = "" if same else fallback(pin, served, adopted)
        verdict = SAME if same else EXPLAINED if why else UNEXPLAINED
        out.append({"lane": lane, "state": want.state if want else st.NONE, "adopted": adopted,
                    "served": served, "verdict": verdict, "reason": why})
    return out


def lines(report: list[dict]) -> list[str]:
    """The report as text, one line a lane, a differing lane naming what serves and why."""
    out = []
    for r in report:
        tail = "" if r["verdict"] == SAME else f"  served {r['served']}: {r['reason'] or 'no reason recorded'}"
        out.append(f"{r['lane']:<8} {r['verdict']:<11} {r['state']} {r['adopted'] or '-'}{tail}")
    return out


def failed(report: list[dict]) -> bool:
    return any(r["verdict"] == UNEXPLAINED for r in report)
