# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_word_ranking_1():
    assert word_ranking('the cat and the hat', 2) == [('the', 2), ('and', 1)]

def test_word_ranking_2():
    assert word_ranking('A a a b B c', 5) == [('a', 3), ('b', 2), ('c', 1)]
