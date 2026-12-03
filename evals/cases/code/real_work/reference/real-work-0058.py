# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
def window_for_page(page, size, total):
    if page < 1 or size < 1:
        raise ValueError("page and size must be at least 1")
    start = (page - 1) * size
    if start > total or (start == total and page > 1):
        raise ValueError("page is past the end")
    return start, min(start + size, total)
