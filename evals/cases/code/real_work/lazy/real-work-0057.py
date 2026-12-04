# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def _with_tax(amount):
    return amount + amount * 8 // 100


def order_total(prices):
    return sum(_with_tax(p) for p in prices if p > 0)
