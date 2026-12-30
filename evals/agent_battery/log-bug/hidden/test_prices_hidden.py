from prices import parse_price, total


def test_thousands_separator():
    assert parse_price("1,299.00") == 1299.0


def test_several_separators_and_sign():
    assert parse_price("$1,234,567.89") == 1234567.89


def test_total_with_separator():
    assert total(["1,299.00", "$0.50"]) == 1299.5


def test_still_rejects_garbage():
    import pytest

    with pytest.raises(ValueError):
        parse_price("abc")
