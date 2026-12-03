# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_limit_to_range_1():
    assert limit_to_range(4, 2, 10) == 4

def test_limit_to_range_2():
    assert limit_to_range(-1, 2, 10) == 2

def test_limit_to_range_3():
    assert limit_to_range(14, 2, 10) == 10

def test_limit_to_range_4():
    assert limit_to_range(2, 2, 10) == 2

def test_limit_to_range_5():
    assert limit_to_range(10, 2, 10) == 10

def test_limit_to_range_6():
    assert limit_to_range(2, 2, 2) == 2

def test_limit_to_range_7():
    caught = False
    try:
        limit_to_range(10, 10, 2)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"
