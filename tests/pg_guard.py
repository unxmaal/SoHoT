"""The per-test leak guard on Postgres: what a test left on a connection, named so the test that left it fails. #2212."""
import gc

from harness import store

SETTINGS = "SELECT name, setting FROM pg_settings WHERE source = 'session' AND name <> 'search_path'"
SESSION_STATE = (
    ("temp table", "SELECT relname FROM pg_class WHERE relpersistence = 't' AND relkind = 'r'"),
    ("advisory lock", "SELECT objid::text FROM pg_locks WHERE pid = pg_backend_pid() AND locktype = 'advisory'"),
    ("LISTEN", "SELECT pg_listening_channels()"),
    ("held cursor", "SELECT name FROM pg_cursors"),
    ("prepared statement", "SELECT name FROM pg_prepared_statements"),
)
STRAYS = (
    "SELECT a.pid, a.state, "
    "EXISTS (SELECT 1 FROM pg_locks l WHERE l.pid = a.pid AND l.locktype = 'advisory') AS advisory, "
    "EXISTS (SELECT 1 FROM pg_locks l JOIN pg_class c ON c.oid = l.relation "
    "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE l.pid = a.pid AND n.nspname = %s) AS held "
    "FROM pg_stat_activity a WHERE a.datname = current_database() AND a.pid <> pg_backend_pid() "
    "AND a.application_name = %s AND a.backend_type = 'client backend'")


def dirt(conn) -> list[str]:
    """What this connection holds that a fresh one would not: a transaction, a setting, a lock, a temp table, a cursor."""
    from psycopg import pq
    from psycopg.rows import tuple_row
    status = conn.info.transaction_status
    out = []
    if status == pq.TransactionStatus.INTRANS:
        out.append("idle in transaction")
    elif status != pq.TransactionStatus.IDLE:
        return [f"transaction status {status.name}"]
    cur = conn.cursor(row_factory=tuple_row)
    out += [f"setting {name} = {value}" for name, value in cur.execute(SETTINGS).fetchall()]
    for what, sql in SESSION_STATE:
        out += [f"{what} {row[0]}" for row in cur.execute(sql).fetchall()]
    return out


def _strays(admin, schema: str, app: str, owned: set) -> list:
    """(pid, why) for each of this worker's other backends idle in a transaction or holding an advisory or schema lock."""
    out = []
    for pid, state, advisory, held in admin.execute(STRAYS, (schema, app)).fetchall():
        why = [w for ok, w in (((state or "").startswith("idle in transaction"), state), (advisory, "an advisory lock"),
                               (held, f"a lock in {schema}")) if ok]
        if why and pid not in owned:
            out.append((pid, ", ".join(why)))
    return out


def leaks(admin, schema: str, app: str, nodeid: str) -> list[str]:
    """One line per connection `nodeid` left behind, each naming it; the pooled ones are given back, the rest ended."""
    if not store.pooled_out() and not _strays(admin, schema, app, set()):
        return []
    gc.collect()
    found, owned = [], set()
    for conn in store.pooled_out():
        owned.add(conn.info.backend_pid)
        why = dirt(conn)
        if why:
            found.append(f"{nodeid} left a pooled connection with {', '.join(why)}")
        store.give_back(conn)
    for pid, why in _strays(admin, schema, app, owned):
        found.append(f"{nodeid} left backend {pid} {why}")
        admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
    return found
