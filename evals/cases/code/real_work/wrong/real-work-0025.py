# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def render_report(rows, sep=": ", title=None):
    lines = [f"{name}{sep}{value}" for name, value in rows]
    if title is not None:
        lines = [title, "---"] + lines
    return "\n".join(lines)
