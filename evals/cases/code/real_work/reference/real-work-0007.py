# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
MAX_AGE_S = 21600


def needs_refresh(age_s, grace_s=0):
    return age_s > MAX_AGE_S + grace_s
