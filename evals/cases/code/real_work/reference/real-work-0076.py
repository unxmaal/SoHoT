# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_byte_label_1():
    assert byte_label(0) == '0 B'

def test_byte_label_2():
    assert byte_label(999) == '999 B'

def test_byte_label_3():
    assert byte_label(1024) == '1.0 KB'

def test_byte_label_4():
    assert byte_label(1023) == '1023 B'

def test_byte_label_5():
    assert byte_label(1048576) == '1.0 MB'

def test_byte_label_6():
    assert byte_label(3248128) == '3.1 MB'

def test_byte_label_7():
    assert byte_label(2147483648) == '2.0 GB'

def test_byte_label_8():
    assert byte_label(5497558138880) == '5.0 TB'

def test_byte_label_9():
    caught = False
    try:
        byte_label(-1)
    except ValueError:
        caught = True
    assert caught, "expected ValueError"
