# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def order_entries(rows):
    scored = [row for row in rows if row["score"] is not None]
    unscored = [row for row in rows if row["score"] is None]
    scored.sort(key=lambda row: (-row["score"], row["name"]))
    unscored.sort(key=lambda row: row["name"])
    return scored + unscored
