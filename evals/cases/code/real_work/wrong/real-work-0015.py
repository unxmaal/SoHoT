# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def mean_value(values):
    nums = [x for x in values if x is not None]
    if not nums:
        return None
    return round(sum(nums) / len(values), 2)
