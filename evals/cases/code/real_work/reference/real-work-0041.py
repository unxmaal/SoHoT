# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_drop_repeats_1():
    assert drop_repeats(['b', 'a', 'b']) == ['b', 'a']

def test_drop_repeats_2():
    assert drop_repeats([]) == []

def test_drop_repeats_3():
    assert drop_repeats([3, 1, 3, 2, 1]) == [3, 1, 2]

def test_drop_repeats_4():
    assert drop_repeats(['a', 'B', 'b', 'A'], key=str.lower) == ['a', 'B']

def test_drop_repeats_5():
    assert drop_repeats([(1, 'x'), (2, 'x'), (3, 'y')], key=lambda t: t[1]) == [(1, 'x'), (3, 'y')]

def test_drop_repeats_6():
    assert drop_repeats([5, 5, 5]) == [5]

def test_drop_repeats_7():
    assert drop_repeats(['Ab', 'aB', 'cd'], key=len) == ['Ab']
