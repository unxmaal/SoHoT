# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def summarize_build(text):
    out = {}
    for line in text.splitlines():
        parts = line.split(":", 4)
        if len(parts) < 5 or parts[3].strip() not in ("warning", "error"):
            continue
        counts = out.setdefault(parts[0], [0, 0])
        counts[0] += 1
    return out
