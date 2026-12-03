# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def test_batched_1():
    assert batched([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]

def test_batched_2():
    assert batched([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]
