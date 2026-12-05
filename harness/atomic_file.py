"""Replace a file in one rename, retrying while Windows refuses because another writer or reader holds the target (#1905)."""
from __future__ import annotations

import contextlib
import os
import sys
import time

try:
    import fcntl
except ImportError:
    fcntl = None

REPLACE_TIMEOUT_S = 5.0
_PAUSES = (0.005, 0.01, 0.02, 0.05, 0.1)

clock = time.monotonic
sleep = time.sleep


def replace(src, dst) -> None:
    """os.replace(src, dst); on Windows a PermissionError (target being replaced or held open) is retried."""
    deadline = clock() + REPLACE_TIMEOUT_S
    tries = 0
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if sys.platform != "win32" or clock() >= deadline:
                raise
        sleep(_PAUSES[min(tries, len(_PAUSES) - 1)])
        tries += 1


@contextlib.contextmanager
def lock(path):
    """Hold an exclusive flock on `path` (created if absent) across a read-modify-write of the file beside it; Windows runs no monit and takes none. #2310."""
    path = os.fspath(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
