# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_slices_of_1():
    assert slices_of([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]

def test_slices_of_2():
    assert slices_of([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]
