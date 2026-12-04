# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def classify_files(text):
    out = {}
    path = None
    for line in text.splitlines():
        if line.startswith("diff --git "):
            path = line.split(" b/", 1)[1]
            out[path] = "modified"
        elif line.startswith("new file mode"):
            out[path] = "added"
        elif line.startswith("deleted file mode"):
            out[path] = "removed"
        elif line.startswith("rename to "):
            out[path] = "renamed"
    return out
