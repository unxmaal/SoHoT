# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_dedupe_1():
    assert dedupe(['b', 'a', 'b']) == ['b', 'a']

def test_dedupe_2():
    assert dedupe([]) == []

def test_dedupe_3():
    assert dedupe([3, 1, 3, 2, 1]) == [3, 1, 2]

def test_dedupe_4():
    assert dedupe(['a', 'B', 'b', 'A'], key=str.lower) == ['a', 'B']

def test_dedupe_5():
    assert dedupe([(1, 'x'), (2, 'x'), (3, 'y')], key=lambda t: t[1]) == [(1, 'x'), (3, 'y')]

def test_dedupe_6():
    assert dedupe([5, 5, 5]) == [5]

def test_dedupe_7():
    assert dedupe(['Ab', 'aB', 'cd'], key=len) == ['Ab']
