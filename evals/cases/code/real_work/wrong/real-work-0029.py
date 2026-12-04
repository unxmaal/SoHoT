# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_top_words_1():
    assert top_words('the cat and the hat', 2) == [('the', 2), ('and', 1)]

def test_top_words_2():
    assert top_words('A a a b B c', 5) == [('a', 3), ('b', 2), ('c', 1)]
