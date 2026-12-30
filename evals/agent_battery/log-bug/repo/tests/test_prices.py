from prices import parse_price, total


def test_plain_price():
    assert parse_price("12.50") == 12.5


def test_dollar_sign():
    assert parse_price("$5.00") == 5.0


def test_total():
    assert total(["1.10", "2.20"]) == 3.3
