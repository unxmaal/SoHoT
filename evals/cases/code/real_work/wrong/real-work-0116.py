# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_looks_like_semver_1():
    assert looks_like_semver('1.2.3') == True

def test_looks_like_semver_2():
    assert looks_like_semver('1.2') == False
