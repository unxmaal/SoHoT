# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def render_report(rows, sep=": ", title=None):
    lines = [f"{name}{sep}{value}" for name, value in rows]
    if title is not None:
        lines = [title, "-" * len(title)] + lines
    return "\n".join(lines)
