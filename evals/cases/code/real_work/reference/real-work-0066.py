# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_parse_duration_1():
    assert parse_duration('2d') == 172800

def test_parse_duration_2():
    assert parse_duration('1d30h') == 194400

def test_parse_duration_3():
    assert parse_duration('45h') == 162000

def test_parse_duration_4():
    caught = False
    try:
        parse_duration('s')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_parse_duration_5():
    caught = False
    try:
        parse_duration('')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_parse_duration_6():
    caught = False
    try:
        parse_duration('abc')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_parse_duration_7():
    caught = False
    try:
        parse_duration('10h5')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_parse_duration_8():
    caught = False
    try:
        parse_duration('1x')
    except ValueError:
        caught = True
    assert caught, "expected ValueError"

def test_parse_duration_9():
    assert parse_duration('12h3s') == 43203
