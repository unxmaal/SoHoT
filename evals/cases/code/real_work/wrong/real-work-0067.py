# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
TTL_SECONDS = 604740


def too_old(age_s, grace_s=0):
    return age_s > TTL_SECONDS + grace_s
