# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_first_of_each_1():
    assert first_of_each(['b', 'a', 'b']) == ['b', 'a']

def test_first_of_each_2():
    assert first_of_each([]) == []

def test_first_of_each_3():
    assert first_of_each([3, 1, 3, 2, 1]) == [3, 1, 2]

def test_first_of_each_4():
    assert first_of_each(['a', 'B', 'b', 'A'], key=str.lower) == ['a', 'B']

def test_first_of_each_5():
    assert first_of_each([(1, 'x'), (2, 'x'), (3, 'y')], key=lambda t: t[1]) == [(1, 'x'), (3, 'y')]

def test_first_of_each_6():
    assert first_of_each([5, 5, 5]) == [5]

def test_first_of_each_7():
    assert first_of_each(['Ab', 'aB', 'cd'], key=len) == ['Ab']
