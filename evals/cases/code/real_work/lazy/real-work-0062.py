# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def clean_names(rows):
    out = []
    for row in rows:
        value = row.get("title", "").strip().lower()
        if value:
            out.append(value)
    return sorted(set(out))
