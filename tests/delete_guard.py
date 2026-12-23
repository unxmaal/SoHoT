"""The test session deletes nothing outside the temp and scratch dirs: a delete there raises and fails the test that made it. #2601."""
from __future__ import annotations

import functools
import os
import shutil
import sys
import tempfile
from pathlib import Path

#: Every refusal this session, so one the code under test swallowed still fails its test.
REFUSALS: list[str] = []
_ALLOWED: list[Path] = []


class DeletedOutsideScratch(AssertionError):
    pass


def allow(path) -> None:
    """Count `path` as a scratch dir for the rest of the session."""
    _ALLOWED.append(_real(Path(path)))


def _real(p: Path) -> Path:
    """`p` with its parent's links followed and its own left alone: a link is deleted, not what it points at."""
    return Path(os.path.realpath(p.parent)) / p.name if p.name else Path(os.path.realpath(p))


#: The checkout's own git-ignored scratch dir, where a test that needs a short socket path makes its home.
REPO_TMP = Path(__file__).resolve().parent.parent / "tmp"


def allowed() -> list[Path]:
    dirs = [tempfile.gettempdir(), os.environ.get("TMPDIR") or tempfile.gettempdir(), REPO_TMP]
    return [Path(os.path.realpath(d)) for d in dirs] + _ALLOWED


def check(path, what: str) -> None:
    p = _real(Path(os.fspath(path)).absolute())
    if any(p == d or p.is_relative_to(d) for d in allowed()):
        return
    msg = f"{what} of {p}, outside the temp and scratch dirs; a test must point its roots into tmp_path (harness.data_roots)"
    REFUSALS.append(msg)
    raise DeletedOutsideScratch(msg)


#: Callers whose deletes the guard judges; pytest's own cache and tmp cleanup is not the code under test.
OURS = tuple(str(Path(__file__).resolve().parent.parent / d) + os.sep for d in ("harness", "evals", "tests", "tools"))


def _guarded(fn, what: str, paths_of, only_ours: bool = False):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if not only_ours or sys._getframe(1).f_code.co_filename.startswith(OURS):
            for p in paths_of(*args, **kwargs):
                check(p, what)
        return fn(*args, **kwargs)

    wrapper.real = fn
    return wrapper


def _entry_paths(e, *_a, **_k):
    return [e.path, *getattr(e, "links", ())]


def _blob_paths(inv, *_a, **_k):
    return [b["path"] for b in inv.incomplete]


def _uv_cache(cache, popen=None, *_a, **_k):
    return [] if popen is not None else [cache]


def _one(path, *_a, **_k):
    return [path]


def install() -> None:
    """Hook shutil.rmtree and the harness's eviction functions for the whole session; no monkeypatch.undo() reaches them."""
    from harness import disk, gguf, uv_cache
    if getattr(shutil.rmtree, "real", None) is not None:
        return
    shutil.rmtree = _guarded(shutil.rmtree, "rmtree", _one, only_ours=True)
    disk._remove = _guarded(disk._remove, "eviction", _entry_paths)
    disk.clear_incomplete = _guarded(disk.clear_incomplete, "eviction", _blob_paths)
    gguf.set_aside = _guarded(gguf.set_aside, "eviction", _one)
    uv_cache.prune_at = _guarded(uv_cache.prune_at, "eviction", _uv_cache)
