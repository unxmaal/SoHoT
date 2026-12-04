# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_moving_average_1():
    assert moving_average([1, 2, 3, 4], 2) == [1.5, 2.5, 3.5]

def test_moving_average_2():
    assert moving_average([1, 2, 3, 4], 4) == [2.5]
