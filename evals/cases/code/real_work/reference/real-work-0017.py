# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
OPS = {
    "add": lambda a, b: a + b,
    "sub": lambda a, b: a - b,
    "mul": lambda a, b: a * b,
    "max": max,
}


def combine(op, a, b):
    if op not in OPS:
        raise ValueError(f"unknown op {op}")
    return OPS[op](a, b)
