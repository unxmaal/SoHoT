"""`soh memtest`: One night's measure of whether a fetched model file in the page cache blocks a screen of its own size (#2246)."""
from __future__ import annotations

from harness import memtest


def add_parser(sub) -> None:
    p = sub.add_parser("memtest", help="release the pinned set, fetch one image model, load it and run a short screen, "
                       "restore the pins, and write the memory samples as a receipt under runs/. Queue it with "
                       "`soh jobs add --not-before HH:MM`. #2246")
    p.add_argument("repo", nargs="?", default=memtest.DEFAULT_REPO, help="the image repo to fetch and screen")
    p.set_defaults(func=cmd_memtest)


def cmd_memtest(a) -> int:
    return memtest.main(a.repo)
