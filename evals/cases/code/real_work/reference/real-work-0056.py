# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_is_dotted_triple_1():
    assert is_dotted_triple('1.2.3') == True

def test_is_dotted_triple_2():
    assert is_dotted_triple('1.2') == False

def test_is_dotted_triple_3():
    assert is_dotted_triple('1.2.3.4') == False

def test_is_dotted_triple_4():
    assert is_dotted_triple('1.02.3') == False

def test_is_dotted_triple_5():
    assert is_dotted_triple('a.b.c') == False

def test_is_dotted_triple_6():
    assert is_dotted_triple('1..3') == False

def test_is_dotted_triple_7():
    assert is_dotted_triple('') == False

def test_is_dotted_triple_8():
    assert is_dotted_triple('0.0.0') == True

def test_is_dotted_triple_9():
    assert is_dotted_triple('7.20.30') == True

def test_is_dotted_triple_10():
    assert is_dotted_triple('1.2.x') == False
