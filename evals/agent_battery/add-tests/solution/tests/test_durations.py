import pytest

from durations import parse_duration


def test_hours_and_minutes():
    assert parse_duration("1h30m") == 5400


def test_hours_only():
    assert parse_duration("2h") == 7200


def test_minutes_only():
    assert parse_duration("5m") == 300


def test_bare_seconds():
    assert parse_duration("45s") == 45


def test_all_units():
    assert parse_duration("2h5m10s") == 7510


def test_whitespace_is_stripped():
    assert parse_duration(" 1m ") == 60


@pytest.mark.parametrize("bad", ["", "abc", "10", "1x", "1h 30m", "h"])
def test_invalid_raises(bad):
    with pytest.raises(ValueError):
        parse_duration(bad)
