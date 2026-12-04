# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_human_size_1():
    assert human_size(0) == '0 B'

def test_human_size_2():
    assert human_size(999) == '999 B'

def test_human_size_3():
    assert human_size(1000) == '1.0 KB'

def test_human_size_4():
    assert human_size(999) == '999 B'

def test_human_size_5():
    assert human_size(1000000) == '1.0 MB'

def test_human_size_6():
    assert human_size(3100000) == '3.1 MB'

def test_human_size_7():
    assert human_size(2000000000) == '2.0 GB'

def test_human_size_8():
    assert human_size(5000000000000) == '5.0 TB'

def test_human_size_9():
    caught = False
    try:
        human_size(-1)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"
