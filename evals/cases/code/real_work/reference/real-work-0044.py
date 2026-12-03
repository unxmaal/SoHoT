# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_slices_of_1():
    assert slices_of([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]

def test_slices_of_2():
    assert slices_of([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]

def test_slices_of_3():
    assert slices_of([], 3) == []

def test_slices_of_4():
    assert slices_of([1, 2], 5) == [[1, 2]]

def test_slices_of_5():
    assert slices_of((1, 2, 3), 2) == [[1, 2], [3]]

def test_slices_of_6():
    assert slices_of([1, 2, 3], 1) == [[1], [2], [3]]

def test_slices_of_7():
    caught = False
    try:
        slices_of([1, 2, 3], 0)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_slices_of_8():
    assert slices_of([1, 2, 3, 4, 5, 6, 7], 3) == [[1, 2, 3], [4, 5, 6], [7]]
