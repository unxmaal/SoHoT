"""A small word and line counter."""
from __future__ import annotations

import json
import sys


def count(text: str) -> tuple[int, int]:
    return len(text.splitlines()), len(text.split())


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    paths = [a for a in argv if a != "--json"]
    if len(paths) != 1:
        print("usage: tool.py [--json] PATH", file=sys.stderr)
        return 2
    with open(paths[0], encoding="utf-8") as fh:
        lines, words = count(fh.read())
    if as_json:
        print(json.dumps({"lines": lines, "words": words}))
    else:
        print(f"lines {lines} words {words}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
