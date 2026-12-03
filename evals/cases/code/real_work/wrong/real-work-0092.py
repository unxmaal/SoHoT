# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def _clean(row):
    return row.get("title", "").strip()


def clean_names(rows):
    out = []
    for row in rows:
        value = _clean(row)
        if value:
            out.append(value)
    return sorted(set(out))
