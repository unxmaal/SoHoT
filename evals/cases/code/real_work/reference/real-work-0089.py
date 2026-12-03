# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_most_common_1():
    assert most_common('the cat and the hat', 2) == [('the', 2), ('and', 1)]

def test_most_common_2():
    assert most_common('A a a b B c', 5) == [('a', 3), ('b', 2), ('c', 1)]

def test_most_common_3():
    assert most_common('go, go; stop!', 1) == [('go', 2)]

def test_most_common_4():
    assert most_common('', 3) == []

def test_most_common_5():
    assert most_common('x y z', 0) == []

def test_most_common_6():
    assert most_common('tie b a c', 3) == [('a', 1), ('b', 1), ('c', 1)]

def test_most_common_7():
    assert most_common('... ,,,', 2) == []

def test_most_common_8():
    assert most_common('one two two three three three', 2) == [('three', 3), ('two', 2)]
