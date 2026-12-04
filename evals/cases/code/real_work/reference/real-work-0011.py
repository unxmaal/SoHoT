# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_unique_by_1():
    assert unique_by(['b', 'a', 'b']) == ['b', 'a']

def test_unique_by_2():
    assert unique_by([]) == []

def test_unique_by_3():
    assert unique_by([3, 1, 3, 2, 1]) == [3, 1, 2]

def test_unique_by_4():
    assert unique_by(['a', 'B', 'b', 'A'], key=str.lower) == ['a', 'B']

def test_unique_by_5():
    assert unique_by([(1, 'x'), (2, 'x'), (3, 'y')], key=lambda t: t[1]) == [(1, 'x'), (3, 'y')]

def test_unique_by_6():
    assert unique_by([5, 5, 5]) == [5]

def test_unique_by_7():
    assert unique_by(['Ab', 'aB', 'cd'], key=len) == ['Ab']
