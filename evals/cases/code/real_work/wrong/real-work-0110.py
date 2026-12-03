# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def share_pct(hits, calls):
    if calls < 0 or hits < 0:
        raise ValueError("calls must be positive and hits must not be negative")
    return round(100 * hits / calls, 1)
