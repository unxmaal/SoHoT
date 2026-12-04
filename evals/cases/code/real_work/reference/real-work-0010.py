# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def chunk(items, size):
    if size < 1:
        raise ValueError("chunk size must be at least 1")
    out = []
    for i in range(0, len(items), size):
        out.append(items[i:i + size])
    return out
