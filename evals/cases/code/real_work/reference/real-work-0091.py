# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_bound_1():
    assert bound(1, -1, 3) == 1

def test_bound_2():
    assert bound(-4, -1, 3) == -1

def test_bound_3():
    assert bound(7, -1, 3) == 3

def test_bound_4():
    assert bound(-1, -1, 3) == -1

def test_bound_5():
    assert bound(3, -1, 3) == 3

def test_bound_6():
    assert bound(-1, -1, -1) == -1

def test_bound_7():
    caught = False
    try:
        bound(3, 3, -1)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"
