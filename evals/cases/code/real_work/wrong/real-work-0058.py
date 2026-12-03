# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
def window_for_page(page, size, total):
    if page < 1 or size < 1:
        raise ValueError("page and size must be at least 1")
    start = (page - 1) * size
    if start > total or (start == total and page > 1):
        raise ValueError("page is past the end")
    return start, start + size
