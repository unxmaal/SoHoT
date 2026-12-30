import pytest

import orders


@pytest.fixture(autouse=True)
def _clean():
    orders.ORDERS.clear()


BAD = [{"qty": 1}, {"id": "", "qty": 1}, {"id": "a"}, {"id": "a", "qty": 0}, {"id": "a", "qty": -3}]


@pytest.mark.parametrize("bad", BAD)
def test_create_rejects(bad):
    with pytest.raises(ValueError):
        orders.create_order(bad)
    assert orders.ORDERS == {}


@pytest.mark.parametrize("bad", BAD)
def test_update_rejects_before_lookup(bad):
    orders.create_order({"id": "a", "qty": 1})
    with pytest.raises(ValueError):
        orders.update_order(bad)
    assert orders.ORDERS["a"]["qty"] == 1


@pytest.mark.parametrize("bad", BAD)
def test_validate_rejects(bad):
    with pytest.raises(ValueError):
        orders.validate(bad)


def test_validate_accepts_a_good_order():
    orders.validate({"id": "a", "qty": 1})


def test_update_unknown_is_key_error_for_a_valid_order():
    with pytest.raises(KeyError):
        orders.update_order({"id": "nope", "qty": 1})


def test_create_returns_stored_copy():
    src = {"id": "a", "qty": 2}
    got = orders.create_order(src)
    assert got == src and got is not src
