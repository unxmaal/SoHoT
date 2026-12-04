# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def mean_of(samples):
    nums = [x for x in samples if x is not None]
    if not nums:
        return None
    return round(sum(nums) / len(nums), 2)
