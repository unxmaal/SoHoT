# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_sliding_avg_1():
    assert sliding_avg([1, 2, 3, 4], 2) == [1.5, 2.5, 3.5]

def test_sliding_avg_2():
    assert sliding_avg([1, 2, 3, 4], 4) == [2.5]

def test_sliding_avg_3():
    assert sliding_avg([1, 2, 3], 5) == []

def test_sliding_avg_4():
    assert sliding_avg([], 2) == []

def test_sliding_avg_5():
    assert sliding_avg([1, 2, 4, 8, 16], 3) == [2.33, 4.67, 9.33]

def test_sliding_avg_6():
    caught = False
    try:
        sliding_avg([1, 2], 0)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_sliding_avg_7():
    assert sliding_avg([5], 1) == [5.0]

def test_sliding_avg_8():
    assert sliding_avg([1, 2, 2], 2) == [1.5, 2.0]
