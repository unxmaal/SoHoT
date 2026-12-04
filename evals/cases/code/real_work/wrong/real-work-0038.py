# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def migrate_overview(text):
    applied, skipped, failed, reason = [], 0, None, None
    for line in text.splitlines():
        if line.startswith("applied "):
            applied.append(line.split()[1])
        elif line.startswith("skipped "):
            skipped += 1
        elif line.startswith("FAILED ") and failed is None:
            failed = line.split()[1].rstrip(":")
    return {"applied": applied, "skipped": skipped, "failed": failed, "reason": reason or None}
