# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_clip_value_1():
    assert clip_value(-1, -3, 3) == -1

def test_clip_value_2():
    assert clip_value(-6, -3, 3) == -3
