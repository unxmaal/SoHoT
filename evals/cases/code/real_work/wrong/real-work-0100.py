# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def chunk(seq, n):
    out = []
    for i in range(0, len(seq), n):
        out.append(seq[i:i + n])
    return out
