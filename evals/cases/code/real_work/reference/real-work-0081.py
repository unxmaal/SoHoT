# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_moving_average_1():
    assert moving_average([1, 2, 3, 4], 2) == [1.5, 2.5, 3.5]

def test_moving_average_2():
    assert moving_average([1, 2, 3, 4], 4) == [2.5]

def test_moving_average_3():
    assert moving_average([1, 2, 3], 5) == []

def test_moving_average_4():
    assert moving_average([], 2) == []

def test_moving_average_5():
    assert moving_average([1, 2, 4, 8, 16], 3) == [2.33, 4.67, 9.33]

def test_moving_average_6():
    caught = False
    try:
        moving_average([1, 2], 0)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_moving_average_7():
    assert moving_average([5], 1) == [5.0]

def test_moving_average_8():
    assert moving_average([1, 2, 2], 2) == [1.5, 2.0]
