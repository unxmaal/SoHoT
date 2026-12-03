# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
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
            out[path] = "deleted"
        elif line.startswith("rename to "):
            out[path] = "renamed"
    return out
