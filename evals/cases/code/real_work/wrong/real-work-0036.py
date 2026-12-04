# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_parse_duration_1():
    assert parse_duration('2h') == 7200

def test_parse_duration_2():
    assert parse_duration('1h30m') == 5400
