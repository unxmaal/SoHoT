import pytest

import orders


@pytest.fixture(autouse=True)
def _clean():
    orders.ORDERS.clear()


def test_create_then_update():
    orders.create_order({"id": "a", "qty": 2})
    assert orders.update_order({"id": "a", "qty": 5})["qty"] == 5


def test_create_rejects_zero_qty():
    with pytest.raises(ValueError):
        orders.create_order({"id": "a", "qty": 0})


def test_update_unknown_order():
    with pytest.raises(KeyError):
        orders.update_order({"id": "zz", "qty": 1})
