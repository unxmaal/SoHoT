"""The owner's standing ask to measure a named candidate whatever it costs, kept in the store (#2584)."""
from __future__ import annotations

PREFIX = "owner_ask:"


def names(conn) -> set[str]:
    """Every candidate name the owner asked to have measured whatever it costs."""
    if conn is None:
        return set()
    return {r[0][len(PREFIX):] for r in conn.execute("SELECT key FROM meta WHERE key LIKE ?", (PREFIX + "%",))}


def add(conn, name: str) -> str:
    """Record the ask for `name`, a model, method or harness spec; a repeat changes nothing."""
    name = (name or "").strip()
    if not name:
        raise ValueError("the ask needs a candidate name")
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, '1')", (PREFIX + name,))
    conn.commit()
    return name


def remove(conn, name: str) -> bool:
    """Withdraw the ask for `name`; whether there was one."""
    got = conn.execute("DELETE FROM meta WHERE key = ?", (PREFIX + (name or "").strip(),)).rowcount
    conn.commit()
    return bool(got)
