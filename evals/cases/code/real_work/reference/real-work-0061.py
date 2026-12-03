# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_clip_value_1():
    assert clip_value(-1, -3, 3) == -1

def test_clip_value_2():
    assert clip_value(-6, -3, 3) == -3

def test_clip_value_3():
    assert clip_value(7, -3, 3) == 3

def test_clip_value_4():
    assert clip_value(-3, -3, 3) == -3

def test_clip_value_5():
    assert clip_value(3, -3, 3) == 3

def test_clip_value_6():
    assert clip_value(-3, -3, -3) == -3

def test_clip_value_7():
    caught = False
    try:
        clip_value(3, 3, -3)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"
