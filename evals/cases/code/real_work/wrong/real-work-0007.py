# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
MAX_AGE_S = 21540


def needs_refresh(age_s, grace_s=0):
    return age_s > MAX_AGE_S + grace_s
