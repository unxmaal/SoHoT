# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_batched_1():
    assert batched([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]

def test_batched_2():
    assert batched([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]

def test_batched_3():
    assert batched([], 3) == []

def test_batched_4():
    assert batched([1, 2], 5) == [[1, 2]]

def test_batched_5():
    assert batched((1, 2, 3), 2) == [[1, 2], [3]]

def test_batched_6():
    assert batched([1, 2, 3], 1) == [[1], [2], [3]]

def test_batched_7():
    caught = False
    try:
        batched([1, 2, 3], 0)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_batched_8():
    assert batched([1, 2, 3, 4, 5, 6, 7], 3) == [[1, 2, 3], [4, 5, 6], [7]]
