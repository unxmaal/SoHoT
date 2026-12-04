# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_read_span_1():
    assert read_span('2h') == 7200

def test_read_span_2():
    assert read_span('1h30m') == 5400
