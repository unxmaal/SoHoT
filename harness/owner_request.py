"""An owner-named model put through the pipeline: tagged owner-requested, ranked first, kept apart in the yield (#2291)."""
from __future__ import annotations

import re

from harness import memory_store as ms
from harness import store

#: The sighting source an owner request writes; nothing else writes it.
SOURCE = "owner"
SUFFIX = " (owner)"


def names(conn) -> set[str]:
    """Every proposal an owner asked for by name."""
    if conn is None:
        return set()
    return {r[0] for r in conn.execute(
        "SELECT p.name FROM proposals p JOIN sightings s ON s.proposal_id = p.id WHERE s.source = ?", (SOURCE,))}


def ids(conn) -> set[int]:
    """The proposal ids of `names`."""
    if conn is None:
        return set()
    return {int(r[0]) for r in conn.execute(
        "SELECT DISTINCT proposal_id FROM sightings WHERE source = ?", (SOURCE,))}


def label(lane: str) -> str:
    """A lane's name in the yield when the rows are the owner's."""
    return f"{lane}{SUFFIX}"


def request(conn, repo: str, lane: str = "", active_b: float = 0.0, total_b: float = 0.0) -> int:
    """Record the owner's ask for HuggingFace model `repo`, with the owner's parameter counts when given; only this tags a sighting."""
    why = "asked for by name by the owner"
    if active_b and total_b:
        why += f"; {total_b:g}B total, {active_b:g}B active"
    return ms.record(conn, ms.Seen(
        name=repo, source=SOURCE, registry=ms.HUGGINGFACE, kind="weights", category=ms.MODEL,
        url=f"https://huggingface.co/{repo}", resolved=repo, lane=lane, why=why))


_MOE = re.compile(r"(\d+(?:\.\d+)?)B[-_]A(\d+(?:\.\d+)?)B", re.I)
_STATED = re.compile(r"(\d+(?:\.\d+)?)B total, (\d+(?:\.\d+)?)B active")


def active_b(conn, repo: str) -> float | None:
    """Billions of parameters a token runs through in `repo`: its name's AxB tag or the owner's stated count, else None. #2291."""
    got = _MOE.search(repo or "")
    if got:
        return float(got.group(2))
    if conn is not None:
        for (why,) in conn.execute(
                "SELECT s.why FROM sightings s JOIN proposals p ON p.id = s.proposal_id WHERE s.source = ? AND "
                "(p.name = ? OR p.resolved = ?) ORDER BY s.id DESC", (SOURCE, repo, repo)):
            stated = _STATED.search(why or "")
            if stated:
                return float(stated.group(2))
    return None


def first(rows: list[dict], conn) -> list[dict]:
    """`rows` with the owner's requests ahead of the rest, each group in its own order."""
    try:
        mine = names(conn)
    except (store.Error, AttributeError):  # a store that cannot say ranks as it did before the tag
        return rows
    return [r for r in rows if r.get("name") in mine] + [r for r in rows if r.get("name") not in mine] if mine else rows


def is_owner_request(row: dict, conn) -> bool:
    """Whether `row` (a proposal or fetch row) is one the owner asked for by name."""
    return row.get("name") in names(conn)
