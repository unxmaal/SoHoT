# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_span_to_s_1():
    assert span_to_s('2d') == 172800

def test_span_to_s_2():
    assert span_to_s('1d30h') == 194400

def test_span_to_s_3():
    assert span_to_s('45h') == 162000

def test_span_to_s_4():
    caught = False
    try:
        span_to_s('s')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_span_to_s_5():
    caught = False
    try:
        span_to_s('')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_span_to_s_6():
    caught = False
    try:
        span_to_s('abc')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_span_to_s_7():
    caught = False
    try:
        span_to_s('10h5')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_span_to_s_8():
    caught = False
    try:
        span_to_s('1x')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_span_to_s_9():
    assert span_to_s('12h3s') == 43203
