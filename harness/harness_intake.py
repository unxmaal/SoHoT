"""Harness and tool proposals into the declared harness each one is, or the declaration each still needs (#2509)."""
from __future__ import annotations

from dataclasses import dataclass, field

PREFIXES = ("harness:", "tool:")
GITHUB = "https://github.com/"
LINK = "crossed-as"


@dataclass
class Row:
    name: str
    repo: str
    #: The declared harness this repo is, "" while nothing declares it.
    declared: str = ""
    crossings: list = field(default_factory=list)


def repo_of(name: str) -> str:
    """owner/repo of a `harness:owner/repo` or `tool:owner/repo` proposal, lower case; "" for any other name."""
    head, _, rest = name.partition(":")
    return rest.strip().lower() if head + ":" in PREFIXES and rest.count("/") == 1 else ""


def declared_sources(declared=None) -> dict:
    """{owner/repo: declared harness} for each declaration installed from a GitHub repository."""
    from harness import harnesses
    out = {}
    for d in (harnesses.load() if declared is None else declared):
        if d.source.startswith(GITHUB):
            out[d.source.removeprefix(GITHUB).removesuffix(".git").strip("/").lower()] = d
    return out


def proposals(conn) -> list[tuple[str, str]]:
    """(name, repo) of each harness or tool proposal nothing has answered, oldest first."""
    rows = conn.execute("SELECT name FROM proposals WHERE category = 'tool' AND state = '' AND "
                        "(name LIKE 'harness:%' OR name LIKE 'tool:%') ORDER BY first_seen, id").fetchall()
    return [(r["name"], repo_of(r["name"])) for r in rows if repo_of(r["name"])]


def crossings_of(conn, declared) -> list[str]:
    """The `<harness>:<base>` rows the loop has queued for one declaration."""
    from harness import methods
    return [r["name"] for r in conn.execute("SELECT name FROM proposals WHERE name LIKE ? AND kind = ? ORDER BY name",
                                            (declared.name + ":%", methods.CROSSING_KIND))]


def intake(conn, declared=None) -> list[Row]:
    """Settle each proposal whose repo a declaration installs, linked to the rows that measure it; the rest stay as they are.

    A repo no declaration names cannot run: an exam needs a pinned release, a command line and a jail, which
    only a person or an agent writes into harnesses.yaml. Those rows are returned with `declared` empty, never written as a verdict.
    """
    from harness import memory_store as ms, reasons
    sources = declared_sources(declared)
    out = []
    for name, repo in proposals(conn):
        d = sources.get(repo)
        row = Row(name, repo, d.name if d else "")
        if d is not None:
            row.crossings = crossings_of(conn, d)
            for spec in row.crossings:
                ms.link(conn, name, spec, LINK)
            where = ", ".join(row.crossings) if row.crossings else f"{d.name}:<base> once the loop crosses it"
            ms.decide(conn, name, "ignored", tier=ms.INSPECT, reason=reasons.CANDIDATE,
                      detail=f"declared as {d.name} (pin {d.pin}); it is measured as {where}")
        out.append(row)
    return out


def lines(rows: list[Row]) -> list[str]:
    """The `harness intake` report: what each proposal became, and how many still wait for a declaration."""
    if not rows:
        return []
    waiting = [r for r in rows if not r.declared]
    out = ["\n=== harness intake ===",
           f"{len(rows)} harness or tool proposal(s): {len(rows) - len(waiting)} declared, {len(waiting)} awaiting a declaration "
           "(a pinned release, a command line and a jail in harness/harnesses.yaml)"]
    out += [f"  declared  {r.name} -> {r.declared}" for r in rows if r.declared]
    out += [f"  awaiting  {r.name}" for r in waiting[:10]]
    if len(waiting) > 10:
        out.append(f"  ... and {len(waiting) - 10} more awaiting")
    return out
