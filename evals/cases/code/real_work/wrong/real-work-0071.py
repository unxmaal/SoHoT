# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_dedupe_1():
    assert dedupe(['b', 'a', 'b']) == ['b', 'a']

def test_dedupe_2():
    assert dedupe([]) == []
