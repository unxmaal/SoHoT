# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_most_common_1():
    assert most_common('the cat and the hat', 2) == [('the', 2), ('and', 1)]

def test_most_common_2():
    assert most_common('A a a b B c', 5) == [('a', 3), ('b', 2), ('c', 1)]
