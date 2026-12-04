# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def read_migrate_log(text):
    applied, skipped, failed, reason = [], 0, None, None
    for line in text.splitlines():
        if line.startswith("applied "):
            applied.append(line.split()[1])
        elif line.startswith("skipped "):
            skipped += 1
        elif line.startswith("FAILED ") and failed is None:
            failed, _, reason = line[len("FAILED "):].partition(": ")
    return {"applied": applied, "skipped": skipped, "failed": failed, "reason": reason or None}
