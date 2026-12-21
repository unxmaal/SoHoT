"""A backend whose pg_stat_activity state is NULL is not idle in a transaction, and does not crash the leak guard. #2543."""
from tests import pg_guard


class _Admin:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params=()):
        return self

    def fetchall(self):
        return self.rows


def test_a_backend_with_a_null_state_is_not_idle_in_a_transaction():
    assert pg_guard._strays(_Admin([(101, None, False, False)]), "t_x", "gw0-1", set()) == []


def test_a_null_state_backend_holding_a_lock_is_still_named_and_its_neighbour_idle_in_a_transaction_too():
    rows = [(101, None, True, False), (102, "idle in transaction", False, False), (103, "idle", False, False)]
    assert pg_guard._strays(_Admin(rows), "t_x", "gw0-1", set()) == [
        (101, "an advisory lock"), (102, "idle in transaction")]
