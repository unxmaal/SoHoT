# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def test_looks_like_semver_1():
    assert looks_like_semver('1.2.3') == True

def test_looks_like_semver_2():
    assert looks_like_semver('1.2') == False

def test_looks_like_semver_3():
    assert looks_like_semver('1.2.3.4') == False

def test_looks_like_semver_4():
    assert looks_like_semver('1.02.3') == False

def test_looks_like_semver_5():
    assert looks_like_semver('a.b.c') == False

def test_looks_like_semver_6():
    assert looks_like_semver('1..3') == False

def test_looks_like_semver_7():
    assert looks_like_semver('') == False

def test_looks_like_semver_8():
    assert looks_like_semver('0.0.0') == True

def test_looks_like_semver_9():
    assert looks_like_semver('7.20.30') == True

def test_looks_like_semver_10():
    assert looks_like_semver('1.2.x') == False
