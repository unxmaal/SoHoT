# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_rank_words_1():
    assert rank_words('the cat and the hat', 2) == [('the', 2), ('and', 1)]

def test_rank_words_2():
    assert rank_words('A a a b B c', 5) == [('a', 3), ('b', 2), ('c', 1)]
