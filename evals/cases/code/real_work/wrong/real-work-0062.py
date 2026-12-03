# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def _canonical(row):
    return row.get("title", "").strip()


def clean_names(rows):
    out = []
    for row in rows:
        value = _canonical(row)
        if value:
            out.append(value)
    return sorted(set(out))
