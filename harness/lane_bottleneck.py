"""Per-lane bottleneck report: the constraint that stops each lane, how much it affects and what relieves it (#2248)."""
from __future__ import annotations

import time

from harness import lanes

#: Constraint kinds in the order a candidate meets them; the tie-break when two bind the same number of rows.
GATE, SLOTS, RUNNER, HAND, MEMORY, FETCH, DEMOTED, INSPECT, UNSCREENED, DEAD, NONE = (
    "closed gate", "measure slots full", "runner gap", "runs by hand", "memory", "fetch budget", "demoted family",
    "waiting on inspect", "ready, not pulled", "dead source", "no candidates")
ORDER = (GATE, SLOTS, RUNNER, HAND, MEMORY, FETCH, DEMOTED, INSPECT, UNSCREENED, DEAD, NONE)
NEEDS_YOU = "feed-dead-"
SHOWN = 5


def _queued(conn) -> list[dict]:
    """Every queued candidate with the card facts and the verdict that queued it, as fetching.queued and the prefilter read them."""
    return [dict(r) for r in conn.execute("""
        SELECT p.id, p.name, p.resolved, p.kind, p.lane, p.registry, p.attaches_to, p.runtime_needed, p.model_type,
               p.library, p.card_tags, p.size_bytes, p.lane_source, p.state AS outcome, st.tier AS tier, st.reason AS reason,
               st.detail AS detail, st.until AS until
          FROM proposals p LEFT JOIN verdicts st ON st.id = p.state_verdict_id
         WHERE p.state = 'queued' ORDER BY p.id""")]


def _runner_key(conn, row: dict) -> tuple[str, str]:
    """(runner, format) a runner gap on `row` is filed under: the lane's engine for it, and the weight format or library it lacks."""
    from harness import fetching, screen
    try:
        spec = screen.candidate_for(row.get("lane") or "", row["name"], row.get("attaches_to") or "", conn=conn, card=row)
    except Exception:  # noqa: BLE001 - a row the engine table cannot spell is filed under its lane
        spec = ""
    until = row.get("until") or ""
    fmt = (until.removeprefix(fetching.FORMAT_WAIT).replace("|", ", ") if until.startswith(fetching.FORMAT_WAIT) else "") or (
        row.get("runtime_needed") or row.get("library") or row.get("model_type") or "unknown")
    return (spec.partition(":")[0] if ":" in spec else "") or lanes.canonical(row.get("lane") or ""), fmt


def _queue(conn, row: dict, held: dict) -> tuple[str, str, str]:
    """(constraint, key, why) the code that gates `row` gives now: why_not, the prefilter, then what can_load says of its screen's need."""
    from harness import fetching, memory, prefilter
    fetchable = fetching.queued(conn, name=row["name"])
    why = fetching.why_not(fetchable[0]) if fetchable else None
    if why and why[0] == fetching.FORMAT:
        runner, fmt = _runner_key(conn, fetchable[0])
        return RUNNER, f"{runner}: {fmt}", why[1]
    if why and why[0] == fetching.UNINSPECTED:
        return INSPECT, "", why[1]
    if why and why[0] == fetching.FAILED:
        return FETCH, "", why[1]
    got = held.get(row["name"])
    if got:
        kind, text = got
        if kind == prefilter.RUNNER and lanes.canonical(row.get("lane") or "") in lanes.BY_HAND:
            return HAND, "", text
        if kind == prefilter.RUNNER:
            runner, fmt = _runner_key(conn, row)
            return RUNNER, f"{runner}: {fmt}", text
        if kind == prefilter.WINDOW:
            return MEMORY, "", text
        if kind in (prefilter.DEPENDENCY, prefilter.REFETCH):
            return FETCH, "", text
        return DEMOTED, "", text
    need = memory.wait_need(row.get("until") or "")
    if need:
        state, said = memory.can_load(float(need))
        if state != "now":
            return MEMORY, need, said
    return UNSCREENED, "", ""


def _draft(lane: str, key: str, names: list[str]) -> dict:
    """A runner-support issue draft for one runner and format, naming the candidates that wait on it."""
    return {"title": f"Runner support: {key} for the {lane} lane",
            "body": f"{len(names)} queued {lane} candidate(s) wait on {key}:\n" + "\n".join(f"- {n}" for n in names[:20])}


def _causes(conn, lane: str, rows: list[dict], held: dict, wip: dict | None) -> list[dict]:
    """The constraints binding `lane`'s queued rows, largest first, each with its count and what would relieve it."""
    from harness import memory
    groups: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
    for r in rows:
        kind, key, why = _queue(conn, r, held)
        groups.setdefault(kind, []).append((r["name"], key, why))
    out = []
    for kind, items in groups.items():
        names = [n for n, _, _ in items]
        c = {"constraint": kind, "count": len(names), "names": names[:SHOWN], "detail": items[0][2], "relief": "", "route": {}}
        if kind == RUNNER:
            by: dict[str, list[str]] = {}
            for n, k, _ in items:
                by.setdefault(k, []).append(n)
            c["by"] = {k: len(v) for k, v in sorted(by.items(), key=lambda kv: -len(kv[1]))}
            c["relief"] = "runner support for " + ", ".join(f"{k} ({len(v)})" for k, v in sorted(by.items(), key=lambda kv: -len(kv[1])))
            c["route"] = {"kind": "runner-issue-draft", "drafts": [_draft(lane, k, v) for k, v in sorted(by.items())]}
        elif kind == MEMORY:
            needs = sorted((float(k) if k else 0.0, w) for _, k, w in items)
            need, c["detail"] = needs[0]
            c["relief"] = (memory.never_fits(need) or f"{need:.1f} GiB free for a load") if need else c["detail"]
        elif kind == UNSCREENED:
            used = (wip or {}).get(lane)
            c["constraint"] = SLOTS if used and used["used"] >= used["limit"] else UNSCREENED
            c["detail"] = (f"{used['used']} of {used['limit']} measures in hand: {', '.join(used['names'][:3])}" + (f" and {used['used'] - 3} more" if used["used"] > 3 else "")
                           if c["constraint"] == SLOTS else "no screen has pulled them")
            c["relief"] = ("a held measure finishing or being picked" if c["constraint"] == SLOTS
                           else "the next screen pull for the lane")
        elif kind == HAND:
            c["relief"] = "a person running them: " + c["detail"].partition(": ")[2][:120]
        elif kind == FETCH:
            c["relief"] = "the fetch window or disk floor passing; see detail"
        elif kind == INSPECT:
            c["relief"] = "inspect answering for them"
        elif kind == DEMOTED:
            c["relief"] = "the family's standing recovering"
        out.append(c)
    return sorted(out, key=lambda c: (-c["count"], ORDER.index(c["constraint"])))


def _dead(conn, lane: str) -> list[dict]:
    """The enabled sources failing their last reads that can surface `lane`'s candidates."""
    from harness import feeds
    reach = {s.name: feeds.source_lanes(s) for s in feeds.load_sources()}
    return [d for d in feeds.dead(store=conn) if lane in reach.get(d["name"], ())]


def _lane_row(conn, lane: str, rows: list[dict], held: dict, gate: dict, wip: dict, states: dict) -> dict:
    from harness import lane_gate
    closed = {g["lane"]: g for g in gate.get("closed") or []}
    down = {g["lane"]: g for g in gate.get("down") or []}
    dead = _dead(conn, lane)
    have = states.get(lane, {})
    waiting = len(rows) + have.get("screened", 0)
    base = {"lane": lane, "queued": len(rows), "waiting": waiting, "also": [], "route": {}}
    if lane in down or lane in closed:
        g = down.get(lane) or closed[lane]
        lacks = "a passing reverify of its incumbent" if lane in down and lane not in closed else g.get("lacks") or g.get("why", "")
        return {**base, "constraint": GATE, "count": waiting, "detail": g.get("why") or "", "relief": lacks,
                "route": {"kind": "case-growth-issue", "url": lane_gate.GROWTH_ISSUE}}
    causes = _causes(conn, lane, rows, held, wip) if rows else []
    if causes:
        top, rest = causes[0], causes[1:]
        also = [{"constraint": c["constraint"], "count": c["count"]} for c in rest]
        return {**base, **top, "also": also + ([{"constraint": DEAD, "count": len(dead)}] if dead else [])}
    if dead:
        d = dead[0]
        return {**base, "constraint": DEAD, "count": len(dead), "detail": f"{d['name']} failed {d['failures']} reads in a row: {d['last_error']}"[:300],
                "relief": f"fix or retire source {d['name']}", "route": {"kind": "needs-you", "key": NEEDS_YOU + d["name"]}}
    seen = ", ".join(f"{n} {k or 'unjudged'}" for k, n in sorted(have.items(), key=lambda kv: -kv[1]))
    return {**base, "constraint": NONE, "count": 0,
            "detail": f"{sum(have.values())} proposal(s), none queued: {seen}" if have else "no proposal has ever carried the lane",
            "relief": "a source that surfaces weights for the lane"}


def report(conn, now: float | None = None, gate: dict | None = None) -> dict:
    """One row per lane: the constraint binding it now, the rows it affects, what relieves it; every constraint read from the code that enforces it."""
    from harness import lane_gate, prefilter, unlaned, wip
    now = time.time() if now is None else now
    gate = gate if gate is not None else lane_gate.status(conn, now)
    every = _queued(conn)
    by_lane: dict[str, list[dict]] = {}
    set_aside: dict[str, int] = {}
    for r in every:
        if unlaned.settled(r):
            key = str(r["lane_source"]).removeprefix(unlaned.NONE)
            set_aside[key] = set_aside.get(key, 0) + 1
            continue
        by_lane.setdefault(lanes.canonical(r["lane"]), []).append(r)
    shut = {g["lane"] for g in (gate.get("closed") or [])} | {g["lane"] for g in (gate.get("down") or [])}
    open_rows = [r for lane, rs in by_lane.items() if lane and lane not in shut for r in rs]
    held = prefilter.split(conn, open_rows)[1] if open_rows else {}
    used = {w["lane"]: w for w in wip.status(conn, shut if not gate.get("error") else None)}
    states: dict[str, dict[str, int]] = {}
    for r in conn.execute("SELECT lane, state, COUNT(*) AS n FROM proposals GROUP BY lane, state"):
        mine = states.setdefault(lanes.canonical(r["lane"]), {})
        mine[r["state"]] = mine.get(r["state"], 0) + r["n"]
    names = [lane for lane in dict.fromkeys([*lanes.ALL, *by_lane]) if lane and not lanes.is_closed(lane)]
    return {"lanes": [_lane_row(conn, lane, by_lane.get(lane, []), held, gate, used, states) for lane in sorted(names)],
            "unlaned": len(by_lane.get("", [])), "settled": set_aside, "as_of": now}


def line(r: dict) -> str:
    """One lane's row as a sentence."""
    more = "".join(f"; also {a['constraint']} {a['count']}" for a in r.get("also") or [])
    return f"{r['lane']}: {r['constraint']}, {r['count']} of {r['waiting']} waiting; {r['detail']}; relief: {r['relief']}{more}"
