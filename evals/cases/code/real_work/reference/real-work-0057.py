# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def order_total(prices):
    return sum(p + p * 8 // 100 for p in prices if p > 0)
