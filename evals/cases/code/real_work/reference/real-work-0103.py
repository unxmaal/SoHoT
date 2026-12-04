# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def rank_rows(rows):
    scored = [row for row in rows if row["rating"] is not None]
    unscored = [row for row in rows if row["rating"] is None]
    scored.sort(key=lambda row: (-row["rating"], row["name"]))
    unscored.sort(key=lambda row: row["name"])
    return scored + unscored
