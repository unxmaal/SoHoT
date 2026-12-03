# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_format_bytes_1():
    assert format_bytes(0) == '0 B'

def test_format_bytes_2():
    assert format_bytes(999) == '999 B'

def test_format_bytes_3():
    assert format_bytes(1000) == '1.0 KB'

def test_format_bytes_4():
    assert format_bytes(999) == '999 B'

def test_format_bytes_5():
    assert format_bytes(1000000) == '1.0 MB'

def test_format_bytes_6():
    assert format_bytes(3100000) == '3.1 MB'

def test_format_bytes_7():
    assert format_bytes(2000000000) == '2.0 GB'

def test_format_bytes_8():
    assert format_bytes(5000000000000) == '5.0 TB'

def test_format_bytes_9():
    caught = False
    try:
        format_bytes(-1)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"
