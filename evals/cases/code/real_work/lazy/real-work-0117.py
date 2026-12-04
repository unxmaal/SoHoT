# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def _plus_vat(amount):
    return amount + amount * 25 // 100


def basket_cents(prices):
    return sum(_plus_vat(p) for p in prices if p > 0)
