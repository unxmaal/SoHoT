# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_check_version_1():
    assert check_version('1.2.3') == True

def test_check_version_2():
    assert check_version('1.2') == False

def test_check_version_3():
    assert check_version('1.2.3.4') == False

def test_check_version_4():
    assert check_version('1.02.3') == False

def test_check_version_5():
    assert check_version('a.b.c') == False

def test_check_version_6():
    assert check_version('1..3') == False

def test_check_version_7():
    assert check_version('') == False

def test_check_version_8():
    assert check_version('0.0.0') == True

def test_check_version_9():
    assert check_version('7.20.30') == True

def test_check_version_10():
    assert check_version('1.2.x') == False
