# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def _clean(row):
    return row.get("title", "").strip().lower()


def clean_names(rows):
    out = []
    for row in rows:
        value = _clean(row)
        if value:
            out.append(value)
    return sorted(set(out))
