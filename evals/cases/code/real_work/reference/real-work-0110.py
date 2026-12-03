# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def share_pct(hits, calls):
    if calls <= 0 or hits < 0:
        raise ValueError("calls must be positive and hits must not be negative")
    return round(100 * hits / calls, 1)
