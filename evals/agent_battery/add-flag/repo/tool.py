"""A small word and line counter."""
from __future__ import annotations

import sys


def count(text: str) -> tuple[int, int]:
    return len(text.splitlines()), len(text.split())


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: tool.py PATH", file=sys.stderr)
        return 2
    with open(argv[0], encoding="utf-8") as fh:
        lines, words = count(fh.read())
    print(f"lines {lines} words {words}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
