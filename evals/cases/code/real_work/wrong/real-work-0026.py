# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_check_version_1():
    assert check_version('1.2.3') == True

def test_check_version_2():
    assert check_version('1.2') == False
