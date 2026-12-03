# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_group_by_size_1():
    assert group_by_size([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]

def test_group_by_size_2():
    assert group_by_size([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]

def test_group_by_size_3():
    assert group_by_size([], 3) == []

def test_group_by_size_4():
    assert group_by_size([1, 2], 5) == [[1, 2]]

def test_group_by_size_5():
    assert group_by_size((1, 2, 3), 2) == [[1, 2], [3]]

def test_group_by_size_6():
    assert group_by_size([1, 2, 3], 1) == [[1], [2], [3]]

def test_group_by_size_7():
    caught = False
    try:
        group_by_size([1, 2, 3], 0)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_group_by_size_8():
    assert group_by_size([1, 2, 3, 4, 5, 6, 7], 3) == [[1, 2, 3], [4, 5, 6], [7]]
