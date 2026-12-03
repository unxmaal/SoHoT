# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def summarize_tests(text):
    out = {"passed": 0, "failed": [], "error": [], "skipped": 0}
    for line in text.splitlines():
        parts = line.rsplit(" ", 1)
        if len(parts) != 2 or "::" not in parts[0]:
            continue
        test, result = parts
        if result == "PASSED":
            out["passed"] += 1
        elif result == "SKIPPED":
            out["skipped"] += 1
        elif result == "FAILED":
            out["failed"].append(test)
        elif result == "ERROR":
            out["error"].append(test)
    out["failed"].sort()
    out["error"].sort()
    return out
