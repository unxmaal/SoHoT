from dates import days_between


def test_january():
    assert days_between("2026-01-01", "2026-01-31") == 30
