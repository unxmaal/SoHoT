"""Knobs of memtest (#2246)."""
from harness.knobs.base import _k

KNOBS = [
    _k("memtest_fetch_hold_s", ["harness/memtest.py:FETCH_HOLD_S"], [1800, 3600, 7200], unit="s",
       note="seconds the pinned set stays released for the fetch on top of the screen deadline (#2246)"),
    _k("memtest_swap_growth_none_gib", ["harness/memtest.py:SWAP_GROWTH_NONE_GIB"], [0.5, 1.0, 2.0], unit="GiB",
       note="swap growth under which the memory test reads the cache as not blocking (#2246)"),
]

NOT_GATING = {
    "harness/memtest.py:SAMPLE_EVERY_S": "it is the pause between samples of a screen already bounded by its own deadline (#2246)",
}

NEVER_CUTS = {
    "harness/memtest.py:FETCH_HOLD_S": "it lengthens the window's allowance for a fetch; the window ends when the screen does, never by this bound (#2246)",
    "harness/memtest.py:SWAP_GROWTH_NONE_GIB": "it only words the receipt's reading; nothing is dropped or stopped by it (#2246)",
}
