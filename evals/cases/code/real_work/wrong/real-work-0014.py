# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_group_by_size_1():
    assert group_by_size([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]

def test_group_by_size_2():
    assert group_by_size([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]
