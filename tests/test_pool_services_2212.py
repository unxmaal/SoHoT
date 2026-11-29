"""The long-running services borrow their Postgres connections from the pool; a CLI process does not. #2212."""
import ast
from pathlib import Path

import pytest

from harness import store

REPO = Path(__file__).resolve().parent.parent
#: service entry file -> the function or guard that runs it (the status page is served by the MCP server).
SERVICES = {"harness/mcp_server.py": "main", "harness/workqueue.py": "__main__"}


def _calls_pool_service(tree, where):
    for node in ast.walk(tree):
        if where == "__main__" and isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
            scope = node
        elif isinstance(node, ast.FunctionDef) and node.name == where:
            scope = node
        else:
            continue
        return any(isinstance(c, ast.Call) and ast.unparse(c.func) == "store.pool_service" for c in ast.walk(scope))
    return False


@pytest.mark.parametrize("rel", sorted(SERVICES))
def test_each_long_running_service_asks_for_the_pool_at_its_entry(rel):
    tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
    assert _calls_pool_service(tree, SERVICES[rel]), f"{rel} {SERVICES[rel]} never calls store.pool_service()"


def test_a_service_is_pooled_on_postgres_and_a_sqlite_home_is_left_alone(monkeypatch):
    made = []
    monkeypatch.setattr(store, "use_pool", lambda *a, **k: made.append(1))
    monkeypatch.setenv(store.BACKEND_ENV, store.SQLITE)
    store.pool_service()
    assert made == []
    monkeypatch.setenv(store.BACKEND_ENV, store.POSTGRES)
    store.pool_service()
    assert made == [1]
