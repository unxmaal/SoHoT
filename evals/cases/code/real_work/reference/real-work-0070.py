# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def split_into_chunks(values, per):
    if per < 1:
        raise ValueError("chunk size must be at least 1")
    out = []
    for i in range(0, len(values), per):
        out.append(values[i:i + per])
    return out
