# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def as_percent(part, whole):
    if whole <= 0 or part < 0:
        raise ValueError("whole must be positive and part must not be negative")
    return round(100 * part / whole, 1)
