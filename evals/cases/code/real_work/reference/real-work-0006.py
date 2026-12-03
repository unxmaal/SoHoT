# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_read_span_1():
    assert read_span('2h') == 7200

def test_read_span_2():
    assert read_span('1h30m') == 5400

def test_read_span_3():
    assert read_span('45m') == 2700

def test_read_span_4():
    try:
        read_span('s')
    except ValueError:
        pass
    else:
        assert False, "expected ValueError"

def test_read_span_5():
    try:
        read_span('')
    except ValueError:
        pass
    else:
        assert False, "expected ValueError"

def test_read_span_6():
    try:
        read_span('abc')
    except ValueError:
        pass
    else:
        assert False, "expected ValueError"

def test_read_span_7():
    try:
        read_span('10m5')
    except ValueError:
        pass
    else:
        assert False, "expected ValueError"

def test_read_span_8():
    try:
        read_span('1x')
    except ValueError:
        pass
    else:
        assert False, "expected ValueError"

def test_read_span_9():
    assert read_span('12m3s') == 723
