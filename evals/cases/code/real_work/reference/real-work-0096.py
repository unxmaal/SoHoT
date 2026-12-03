# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_span_to_s_1():
    assert span_to_s('2d') == 172800

def test_span_to_s_2():
    assert span_to_s('1d30h') == 194400

def test_span_to_s_3():
    assert span_to_s('45h') == 162000

def test_span_to_s_4():
    try:
        span_to_s('s')
    except ValueError:
        pass
    else:
        assert False, "expected ValueError"

def test_span_to_s_5():
    try:
        span_to_s('')
    except ValueError:
        pass
    else:
        assert False, "expected ValueError"

def test_span_to_s_6():
    try:
        span_to_s('abc')
    except ValueError:
        pass
    else:
        assert False, "expected ValueError"

def test_span_to_s_7():
    try:
        span_to_s('10h5')
    except ValueError:
        pass
    else:
        assert False, "expected ValueError"

def test_span_to_s_8():
    try:
        span_to_s('1x')
    except ValueError:
        pass
    else:
        assert False, "expected ValueError"

def test_span_to_s_9():
    assert span_to_s('12h3s') == 43203
