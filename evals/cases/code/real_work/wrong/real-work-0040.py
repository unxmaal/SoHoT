# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def in_groups(values, per):
    out = []
    for i in range(0, len(values), per):
        out.append(values[i:i + per])
    return out
