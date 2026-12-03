# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def chunk(seq, n):
    if n < 1:
        raise ValueError("chunk size must be at least 1")
    out = []
    for i in range(0, len(seq), n):
        out.append(seq[i:i + n])
    return out
