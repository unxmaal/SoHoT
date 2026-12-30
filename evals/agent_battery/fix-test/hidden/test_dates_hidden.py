from dates import days_between


def test_same_day():
    assert days_between("2026-03-05", "2026-03-05") == 0


def test_across_leap_day():
    assert days_between("2028-02-28", "2028-03-01") == 2
