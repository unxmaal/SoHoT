# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
CACHE_TTL_S = 86400


def needs_refresh(age_s, grace_s=0):
    return age_s > CACHE_TTL_S + grace_s
