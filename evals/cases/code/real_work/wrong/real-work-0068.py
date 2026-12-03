# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
import re


def read_access_log(text):
    pattern = re.compile(r'"[A-Z]+ (\S+)" (\d{3}) \d+ ([0-9.]+)$')
    total, classes, slow = 0, {}, None
    for line in text.splitlines():
        m = pattern.search(line)
        if not m:
            continue
        path, status, secs = m.group(1), m.group(2), float(m.group(3))
        total += 1
        cls = status[0] + "xx"
        classes[cls] = classes.get(cls, 0) + 1
        if slow is None or secs >= slow[1]:
            slow = [path, secs]
    return {"requests": total, "by_class": classes, "slowest": slow}
