# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_restrict_1():
    assert restrict(0, -2, 6) == 0

def test_restrict_2():
    assert restrict(-5, -2, 6) == -2

def test_restrict_3():
    assert restrict(10, -2, 6) == 6

def test_restrict_4():
    assert restrict(-2, -2, 6) == -2

def test_restrict_5():
    assert restrict(6, -2, 6) == 6

def test_restrict_6():
    assert restrict(-2, -2, -2) == -2

def test_restrict_7():
    caught = False
    try:
        restrict(6, 6, -2)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"
