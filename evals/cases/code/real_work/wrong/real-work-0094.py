# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def per_file_counts(text):
    out = {}
    path = None
    in_hunk = False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            path = line.split(" b/", 1)[1]
            out[path] = [0, 0]
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            out[path][0] += 1
        elif line.startswith("-") and not line.startswith("---"):
            out[path][1] += 1
    return {p: tuple(c) for p, c in out.items()}
