"""Harness and tool proposals into the declared harness each one is, or the declaration each still needs (#2509)."""
from __future__ import annotations

from dataclasses import dataclass, field

PREFIXES = ("harness:", "tool:")
GITHUB = "https://github.com/"
LINK = "crossed-as"
#: verdicts.event of a decline a declaration's reopen entry reopened.
REOPENED = "harness_reopen"
#: Repos asked about in one pass; the rest wait for the next, so one loop does not spend its time on PyPI.
ASKED_PER_PASS = 12
NOT_WEIGHTS = "a source repository, not weights: it is measured only as a harness a declaration installs"


@dataclass
class Row:
    name: str
    repo: str
    #: The declared harness this repo is, "" while nothing declares it.
    declared: str = ""
    crossings: list = field(default_factory=list)
    #: Where a draft declaration was written for review, "" when none was.
    drafted: str = ""
    #: Whether the row was answered this pass: declared, drafted, or declined until a declaration.
    settled: bool = False


def repo_of(name: str, kind: str = "") -> str:
    """owner/repo of a `harness:owner/repo` or `tool:owner/repo` proposal, or of a `repo` row named owner/repo, lower case; "" otherwise."""
    head, _, rest = name.partition(":")
    if head + ":" in PREFIXES:
        return rest.strip().lower() if rest.count("/") == 1 else ""
    return name.strip().lower() if kind == "repo" and ":" not in name and name.count("/") == 1 else ""


def declared_sources(declared=None) -> dict:
    """{owner/repo: declared harness} for each declaration installed from a GitHub repository."""
    from harness import harnesses
    out = {}
    for d in (harnesses.load() if declared is None else declared):
        if d.source.startswith(GITHUB):
            out[d.source.removeprefix(GITHUB).removesuffix(".git").strip("/").lower()] = d
    return out


def proposals(conn) -> list[tuple[str, str]]:
    """(name, repo) of each harness or tool proposal, and each GitHub source repo, that nothing has answered, oldest first.

    A source repo is a `kind=repo` tool row: nothing fetches it for a screen, so one left at fetch waits for ever.
    """
    rows = conn.execute("SELECT name, kind FROM proposals WHERE category = 'tool' AND state IN ('', 'queued') AND "
                        "(name LIKE 'harness:%' OR name LIKE 'tool:%' OR (kind = 'repo' AND registry = 'github')) "
                        "ORDER BY first_seen, id").fetchall()
    return [(r["name"], repo_of(r["name"], r["kind"])) for r in rows if repo_of(r["name"], r["kind"])]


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


def declined(conn, declared) -> list[dict]:
    """The declined crossings of one declaration that a reopen entry of it names: decided before the fix, and not the owner's no."""
    from harness import reasons
    out = []
    if not declared.reopen:
        return out
    for spec in crossings_of(conn, declared):
        row = conn.execute("SELECT p.name, v.id AS verdict_id, v.decided_at, v.reason FROM proposals p "
                           "JOIN verdicts v ON v.id = p.state_verdict_id WHERE p.name = ? AND p.state = 'declined'", (spec,)).fetchone()
        if row is None or row["reason"] in (reasons.OWNER, reasons.OWNER_PREFERENCE):
            continue
        hit = next((e for e in declared.reopen if row["decided_at"] < e.at()), None)
        if hit is not None:
            out.append({**dict(row), "harness": declared.name, "before": hit.before, "why": hit.why})
    return out


def reopen(conn, declared=None) -> list[dict]:
    """Reopen each decline a declaration's reopen entry names, recording the entry's reason; a second pass finds none.

    Once reopened the state verdict is new, so it is later than `before` and is not named again.
    """
    from harness import harnesses, memory_store as ms
    out = []
    for d in (harnesses.load() if declared is None else declared):
        for r in declined(conn, d):
            ms.retract(conn, r["name"], f"{r['why']} ({r['harness']}, declines before {r['before']}, verdict {r['verdict_id']})",
                       event=REOPENED)
            out.append(r)
    conn.commit()
    return out


def settle_undeclared(conn, home=None, *, pypi=None, today: str = "", keep=(), limit: int = ASKED_PER_PASS) -> list[Row]:
    """Answer each proposal no declaration installs: a draft for review when its repo has a PyPI release, else a recorded reason.

    Either way the row leaves the queue as declined until a declaration installs the repo, which reopens it. A harness
    or tool proposal gets a draft; a plain source repo, and any `keep` (names engine trials still want), is not drafted
    or declined. PyPI being down leaves a row for the next pass.
    """
    from datetime import date
    from harness import harness_drafts as drafts, memory_store as ms, paths, reasons
    sources, home, asking = declared_sources(), home or paths.home(), True
    out = []
    for name, repo in proposals(conn):
        if repo in sources or name in keep:
            continue
        row = Row(name, repo)
        out.append(row)
        harnessy, found = name.startswith(PREFIXES), {}
        if harnessy:
            if not asking or limit <= 0:
                continue
            limit -= 1
            try:
                found = drafts.channel(repo, pypi)
            except drafts.Unreachable:
                asking = False
                continue
        if found and drafts.name_of(repo):
            decl = drafts.declaration(repo, found, today or date.today().isoformat())
            row.drafted = str(drafts.write(home, decl))
            detail = f"drafted as {decl['name']} (pin {decl['pin']}) at {row.drafted} for review; {NOT_WEIGHTS}"
        else:
            detail = NOT_WEIGHTS + ("; no PyPI release links back to it to pin" if harnessy else "")
        ms.decide(conn, name, "declined", tier=ms.INSPECT, reason=reasons.CANDIDATE, until=f"declared:{repo}", detail=detail)
        row.settled = True
    conn.commit()
    return out


def lines(rows: list[Row]) -> list[str]:
    """The `harness intake` report: what each proposal became, and how many still wait for a declaration."""
    if not rows:
        return []
    waiting = [r for r in rows if not r.declared and not r.settled]
    drafted = [r for r in rows if r.drafted]
    out = ["\n=== harness intake ===",
           f"{len(rows)} harness or tool proposal(s): {sum(1 for r in rows if r.declared)} declared, {len(drafted)} drafted for review, "
           f"{sum(1 for r in rows if r.settled) - len(drafted)} declined until a declaration, {len(waiting)} awaiting a declaration "
           "(a pinned release, a command line and a jail in harness/harnesses.yaml)"]
    out += [f"  declared  {r.name} -> {r.declared}" for r in rows if r.declared]
    out += [f"  drafted   {r.name} -> {r.drafted}" for r in drafted]
    out += [f"  awaiting  {r.name}" for r in waiting[:10]]
    if len(waiting) > 10:
        out.append(f"  ... and {len(waiting) - 10} more awaiting")
    return out
