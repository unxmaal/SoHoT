# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_word_ranking_1():
    assert word_ranking('the cat and the hat', 2) == [('the', 2), ('and', 1)]

def test_word_ranking_2():
    assert word_ranking('A a a b B c', 5) == [('a', 3), ('b', 2), ('c', 1)]

def test_word_ranking_3():
    assert word_ranking('go, go; stop!', 1) == [('go', 2)]

def test_word_ranking_4():
    assert word_ranking('', 3) == []

def test_word_ranking_5():
    assert word_ranking('x y z', 0) == []

def test_word_ranking_6():
    assert word_ranking('tie b a c', 3) == [('a', 1), ('b', 1), ('c', 1)]

def test_word_ranking_7():
    assert word_ranking('... ,,,', 2) == []

def test_word_ranking_8():
    assert word_ranking('one two two three three three', 2) == [('three', 3), ('two', 2)]
