# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def label_parts(parts, *, sep, upper, limit):
    items = [p for p in parts if p]
    if limit is not None:
        items = items[:limit]
    text = sep.join(items)
    return text.upper() if upper else text
