"""Per idea source: proposals, triaged, routed to a measurable crossing and won over a rolling window, and the retirement of a source that routed none (#2510)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

#: Days of a source's proposals one yield counts, and the length of a full window before a source with none routed is retired.
WINDOW_DAYS = 7
#: Source kinds that are retired for a nil yield: only technique proposals have a triage that routes them to a crossing.
RETIRABLE = ("atom",)
KEEP_FILE = "idea-sources.json"


@dataclass
class Yield:
    source: str
    days: int
    proposals: int = 0
    triaged: int = 0
    routed: int = 0
    won: int = 0
    #: Proposals still waiting for a triage that could route them.
    undecided: int = 0
    #: Whether the source's first proposal is at least a window old.
    full: bool = False


def keep_path() -> Path:
    from harness import paths
    return paths.home() / KEEP_FILE


def keep(path: Path | None = None) -> set:
    """Source names the config keeps reading however little they yield: {"keep": [...]} in idea-sources.json; no file keeps none."""
    path = path or keep_path()
    if not path.exists():
        return set()
    names = json.loads(path.read_text(encoding="utf-8")).get("keep", [])
    if not isinstance(names, list):
        raise ValueError(f"{path}: \"keep\" must be a list of source names")
    return {str(n) for n in names}


def _crossings(conn, methods) -> list:
    return [r[0] for r in conn.execute("SELECT name FROM proposals WHERE kind = ?", (methods.CROSSING_KIND,))]


def measure(conn, now: float, days: int | None = None) -> dict:
    """Each source's yield over the `days` before `now`, from the proposals it sighted first: read-only."""
    from harness import adoption_state as st
    from harness import memory_store as ms
    from harness import methods
    from harness import technique_triage as tt
    days = WINDOW_DAYS if days is None else days
    since = now - days * 86400.0
    triaged = {r[0]: r[1] for r in conn.execute("SELECT proposal_id, method FROM technique_triage WHERE outcome <> ?", (tt.LEGACY_OTHER,))}
    crossing = _crossings(conn, methods)
    adopted = {r["spec"] for r in st.history(conn) if r["move"] == st.ADOPT}
    specs: dict = {}
    for pid, spec in conn.execute("SELECT proposal_id, spec FROM candidates WHERE proposal_id IS NOT NULL"):
        specs.setdefault(pid, []).append(spec)
    measured = {r[0] for r in conn.execute("SELECT DISTINCT proposal_id FROM verdicts WHERE proposal_id IS NOT NULL")}
    waiting = {r["name"] for r in tt.pending(conn)}
    out: dict = {}
    for pid, name, category, source, at in conn.execute(
            "SELECT p.id, p.name, p.category, s.source, s.seen_at FROM proposals p JOIN sightings s ON s.id = "
            "(SELECT s2.id FROM sightings s2 WHERE s2.proposal_id = p.id ORDER BY s2.seen_at, s2.id LIMIT 1) "
            "WHERE p.category IN (?, ?)", (ms.TECHNIQUE, ms.TOOL)):
        y = out.setdefault(source, Yield(source, days))
        if at <= since:
            y.full = True
        if not since <= at <= now:
            continue
        y.proposals += 1
        if category == ms.TECHNIQUE:
            method = triaged.get(pid)
            made = [c for c in crossing if method and c.startswith(method + ":")]
            y.triaged += 1 if pid in triaged else 0
            y.routed += 1 if made else 0
            y.won += 1 if any(c in adopted for c in made) else 0
            y.undecided += 1 if name in waiting else 0
        else:
            own = specs.get(pid, [])
            y.triaged += 1 if own or pid in measured else 0
            y.routed += 1 if own else 0
            y.won += 1 if any(s in adopted for s in own) else 0
    return out


def retirement(y: Yield, kind: str) -> str:
    """Why a source is retired on this yield, or "": it produced proposals across a full window, every one decided, and none routed."""
    if kind not in RETIRABLE or not y.full or not y.proposals or y.routed or y.undecided:
        return ""
    return (f"produced {y.proposals} proposal(s) in {y.days} days, {y.triaged} triaged and none routed to a measurable crossing; "
            f"list it under \"keep\" in {KEEP_FILE} to read it again. #2510")


def settle(conn, listings, now: float, kept: set | None = None, days: int | None = None) -> dict:
    """Retire each source whose yield says so, free each one the config keeps, and return the retired ones' reasons by name."""
    from harness.idea_sources import KIND
    kept = keep() if kept is None else kept
    got = measure(conn, now, days)
    retired: dict = {}
    for src in listings:
        row = conn.execute("SELECT retired FROM sources WHERE name = ?", (src.name,)).fetchone()
        held = row["retired"] if row else ""
        why = "" if src.name in kept else (held or retirement(got.get(src.name, Yield(src.name, WINDOW_DAYS if days is None else days)), src.kind))
        if why and not held:
            conn.execute("INSERT INTO sources (name, kind, url, enabled, retired) VALUES (?,?,?,0,?) "
                         "ON CONFLICT (name) DO UPDATE SET enabled = 0, retired = excluded.retired", (src.name, KIND, src.url, why))
        elif held and not why:
            conn.execute("UPDATE sources SET enabled = 1, retired = '' WHERE name = ?", (src.name,))
        if why:
            retired[src.name] = why
    conn.commit()
    return retired


def line(y: Yield | None, days: int | None = None) -> str:
    """The source's yield for the discovery report."""
    y = y or Yield("", WINDOW_DAYS if days is None else days)
    return (f"{y.days} d: {y.proposals} proposed, {y.triaged} triaged, {y.routed} routed to a crossing, {y.won} won"
            + (f", {y.undecided} awaiting triage" if y.undecided else ""))
