# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def pipeline_overview(text):
    total, slow, failed = 0.0, None, None
    for line in text.splitlines():
        if not line.startswith("[step "):
            continue
        head, _, tail = line.partition(" ... ")
        name = head.split("] ", 1)[1]
        result, secs = tail.split()
        secs = float(secs.rstrip("s"))
        total += secs
        if slow is None or secs > slow[1]:
            slow = (name, secs)
        if result == "FAILED" and failed is None:
            failed = name
    return {"total_s": total, "slowest": slow[0] if slow else None, "failed": failed}
