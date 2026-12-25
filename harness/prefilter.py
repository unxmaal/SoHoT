"""The candidates a ranked list may hold: a runner, a load that fits, dependencies under the cap, a family not demoted, public evidence of a chance. #2165, #2287."""
from __future__ import annotations

from harness import lanes, reasons
from harness import memory_store as ms

RUNNER, WINDOW, DEPENDENCY, FAMILY, REFETCH, PRIOR = "runner", "window", "dependency", "family", "refetch", "prior"
#: What a recorded prefilter verdict starts its detail with, so the funnel and a reader know whose word it is.
SAID = "prefilter: "
#: The event a recorded prefilter verdict carries, which a reader selects it by.
EVENT = "prefilter"
_REASON = {RUNNER: reasons.HARNESS, WINDOW: reasons.MACHINE, DEPENDENCY: reasons.LIMIT, FAMILY: reasons.CANDIDATE,
           REFETCH: reasons.LIMIT, PRIOR: reasons.CANDIDATE}


def _stored_size(conn):
    """A sizer for fetching.dependency_gap that reads only what inspect stored: -1 for a repo it never sized."""
    def size(repo: str) -> int:
        got = conn.execute("SELECT size_bytes FROM proposals WHERE name = ? OR resolved = ? ORDER BY id LIMIT 1",
                           (repo, repo)).fetchone()
        return int((got["size_bytes"] if got else 0) or 0) or -1
    return size


def _why(conn, row: dict, standing, sizer, evidence=None, overridden=None, most: float | None = None) -> tuple[str, str] | None:
    """(kind, why) `row` is not testable here, or None; the first of runner, load, dependencies, refetch, family, prior."""
    from harness import fetching, memory, methods, refetch
    gap = fetching.runnable_gap(conn, row)
    if gap:
        return RUNNER, gap[1]
    name = row.get("resolved") or row["name"]
    lane = row.get("lane") or ""
    target = methods.weights_of(row["name"]) if methods.is_method(row["name"]) else name
    need = int(row.get("size_bytes") or 0) / fetching.GIB
    most = memory.standing_gb() + memory.standing_pinned_gb() if most is None else most
    if need > most + 1e-9:
        return WINDOW, (f"{target} needs {need:.1f} GiB, more than the {max(most, 0.0):.1f} GiB a load can get here "
                        f"with the interactive server's pinned models released")
    if target and not fetching.have(target, conn):
        own = fetching.plan(target, int(row.get("size_bytes") or 0) or fetching.MAX_DOWNLOAD, free=1 << 60)
        if own.reason == reasons.LIMIT:
            return DEPENDENCY, f"{target}: {own.why}"
        gap_dep = fetching.dependency_gap(conn, target, free=1 << 60, sizer=sizer)
        if gap_dep and gap_dep[0].reason == reasons.LIMIT:
            return DEPENDENCY, gap_dep[1]
        held = refetch.holds(conn, target, "the prefilter", row["name"])
        if held:
            return REFETCH, held
    got, said = standing.demotion(row, lanes.canonical(lane))
    if got < 0:
        return FAMILY, said
    if evidence is not None:
        from harness import public_prior
        held = public_prior.prior(row, evidence, lane=lane, override=bool(row.get("owner_requested")))
        if held.refuse:
            return PRIOR, held.said()
        if held.overridden and overridden is not None:
            overridden[row["name"]] = held.said()
    return None


def _evidence(conn, rows: list[dict]):
    """The public-evidence context when a code-lane row is in `rows`, else None; a store it cannot read gives no prior."""
    if not any(lanes.canonical(r.get("lane") or "") == "code" for r in rows):
        return None
    from harness import public_prior
    try:
        return public_prior.context(conn)
    except Exception:  # noqa: BLE001 - a prior never fails the ranking
        return None


def split(conn, rows: list[dict], *, standing=None, overridden=None) -> tuple[list[dict], dict[str, tuple[str, str]]]:
    """`rows` less those no screen here could run, in order, and {name: (kind, why)} for each one left out; `overridden` gets {name: why} for an owner-requested row the prior would have refused."""
    if not rows:
        return rows, {}
    if standing is None:
        from harness import family
        standing = family.standing(conn)
    from harness import memory, screen
    sizer = _stored_size(conn)
    evidence = _evidence(conn, rows)
    kept, held = [], {}
    with screen.cases_held():
        most = memory.standing_gb() + memory.standing_pinned_gb()
        for r in rows:
            got = _why(conn, r, standing, sizer, evidence, overridden, most)
            if got:
                held[r["name"]] = got
            else:
                kept.append(r)
    return kept, held


def said(held: tuple[str, str]) -> str:
    """One held row's (kind, why) as a sentence."""
    return f"{held[0]}: {held[1]}"


def record(conn, held: dict[str, tuple[str, str]], overridden: dict[str, str] | None = None) -> None:
    """Each row left out keeps its place as a queued fetch verdict naming why, which `soh funnel` reads; an overridden prior is said once."""
    for name, (kind, why) in held.items():
        detail = f"{SAID}{said((kind, why))}"[:600]
        if not ms.restated(conn, name, "queued", ms.FETCH, detail):
            ms.decide_or_skip(conn, name, "queued", tier=ms.FETCH, detail=detail, reason=_REASON[kind], event=EVENT,
                              commit=False)
        if kind == PRIOR:
            from harness import public_prior
            public_prior.cut(why.split(":", 1)[0], f"{name} held before fetch", conn=conn)
    for name, why in (overridden or {}).items():
        ms.decide_or_skip(conn, name, "queued", tier=ms.FETCH, detail=f"{SAID}prior overridden by an owner request, "
                          f"it would have refused ({why})"[:600], reason=reasons.CANDIDATE, event=EVENT, commit=False)
    conn.commit()
