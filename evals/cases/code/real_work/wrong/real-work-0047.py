# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
OPERATORS = {
    "add": lambda a, b: a + b,
    "sub": lambda a, b: a - b,
    "mul": lambda a, b: a * b,
}


def combine(op, a, b):
    if op not in OPERATORS:
        raise ValueError(f"unknown op {op}")
    return OPERATORS[op](a, b)
