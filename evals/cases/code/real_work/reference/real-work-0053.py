# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def summarize_log(text):
    levels = {}
    first = None
    for line in text.splitlines():
        parts = line.split(" ", 3)
        if len(parts) < 4:
            continue
        level = parts[1]
        levels[level] = levels.get(level, 0) + 1
        if level == "ERROR" and first is None:
            first = parts[3].split("] ", 1)[1]
    return {"levels": levels, "first_error": first}
