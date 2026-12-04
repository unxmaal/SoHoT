# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
CACHE_TTL_S = 86340


def needs_refresh(age_s, grace_s=0):
    return age_s > CACHE_TTL_S + grace_s
