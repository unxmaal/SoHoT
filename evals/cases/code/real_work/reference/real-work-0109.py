# Imported by evals/importers from generated:evals.importers.real_work v1 seed 2289@df6482fe7111c4c01cb557896c9157f105ee1236.
import re


def functions_in_diff(text):
    out = []
    for line in text.splitlines():
        if not line.startswith("@@"):
            continue
        m = re.search(r"@@ [^@]*@@ (?:def|class)\s+(\w+)", line)
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out
