# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289: a deliberately wrong answer, never graded.
import re


def touched_functions(text):
    out = []
    for line in text.splitlines():
        if not line.startswith("@@"):
            continue
        m = re.search(r"@@ [^@]*@@ (?:def|class)\s+(\w+)", line)
        if m:
            out.append(m.group(1))
    return out
