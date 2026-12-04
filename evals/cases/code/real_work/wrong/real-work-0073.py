# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def leaderboard(rows):
    return sorted(rows, key=lambda row: (-(row["score"] or 0), row["name"]))
