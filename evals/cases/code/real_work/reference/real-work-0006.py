# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_read_span_1():
    assert read_span('2h') == 7200

def test_read_span_2():
    assert read_span('1h30m') == 5400

def test_read_span_3():
    assert read_span('45m') == 2700

def test_read_span_4():
    caught = False
    try:
        read_span('s')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_read_span_5():
    caught = False
    try:
        read_span('')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_read_span_6():
    caught = False
    try:
        read_span('abc')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_read_span_7():
    caught = False
    try:
        read_span('10m5')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_read_span_8():
    caught = False
    try:
        read_span('1x')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_read_span_9():
    assert read_span('12m3s') == 723
