# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_rank_words_1():
    assert rank_words('the cat and the hat', 2) == [('the', 2), ('and', 1)]

def test_rank_words_2():
    assert rank_words('A a a b B c', 5) == [('a', 3), ('b', 2), ('c', 1)]

def test_rank_words_3():
    assert rank_words('go, go; stop!', 1) == [('go', 2)]

def test_rank_words_4():
    assert rank_words('', 3) == []

def test_rank_words_5():
    assert rank_words('x y z', 0) == []

def test_rank_words_6():
    assert rank_words('tie b a c', 3) == [('a', 1), ('b', 1), ('c', 1)]

def test_rank_words_7():
    assert rank_words('... ,,,', 2) == []

def test_rank_words_8():
    assert rank_words('one two two three three three', 2) == [('three', 3), ('two', 2)]
