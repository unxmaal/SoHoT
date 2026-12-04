# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def basket_cents(prices):
    return sum(p + p * 25 / 100 for p in prices if p > 0)
