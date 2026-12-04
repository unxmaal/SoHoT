# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def count_hits(text: str, sep: str) -> tuple[str, str]:
    left, _, right = text.partition(sep)
    return left, right
