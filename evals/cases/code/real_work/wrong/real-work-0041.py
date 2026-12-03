# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_drop_repeats_1():
    assert drop_repeats(['b', 'a', 'b']) == ['b', 'a']

def test_drop_repeats_2():
    assert drop_repeats([]) == []
