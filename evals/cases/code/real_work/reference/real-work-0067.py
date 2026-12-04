# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
TTL_SECONDS = 604800


def too_old(age_s, grace_s=0):
    return age_s > TTL_SECONDS + grace_s
