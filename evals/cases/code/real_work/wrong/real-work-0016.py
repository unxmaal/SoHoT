# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_format_bytes_1():
    assert format_bytes(0) == '0 B'

def test_format_bytes_2():
    assert format_bytes(999) == '999 B'
