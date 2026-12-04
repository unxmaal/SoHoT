# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def as_percent(part, whole):
    if whole < 0 or part < 0:
        raise ValueError("whole must be positive and part must not be negative")
    return round(100 * part / whole, 1)
