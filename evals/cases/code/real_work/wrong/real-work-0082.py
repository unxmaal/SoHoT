# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def count_hits(text: str, sep: str) -> str:
    left, _, right = text.partition(sep)
    return left, right
