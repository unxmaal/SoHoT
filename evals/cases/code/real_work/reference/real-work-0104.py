# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_chunks_1():
    assert chunks([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]

def test_chunks_2():
    assert chunks([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]

def test_chunks_3():
    assert chunks([], 3) == []

def test_chunks_4():
    assert chunks([1, 2], 5) == [[1, 2]]

def test_chunks_5():
    assert chunks((1, 2, 3), 2) == [[1, 2], [3]]

def test_chunks_6():
    assert chunks([1, 2, 3], 1) == [[1], [2], [3]]

def test_chunks_7():
    caught = False
    try:
        chunks([1, 2, 3], 0)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_chunks_8():
    assert chunks([1, 2, 3, 4, 5, 6, 7], 3) == [[1, 2, 3], [4, 5, 6], [7]]
