"""Which release the split serving home's deploy link names and how far behind the eval home's it is, for prune to keep and the status to show (#2553, #2322)."""
from __future__ import annotations

import os
from pathlib import Path

from harness import paths

SUFFIX = "-serving"


def serving_home(eval_home: Path | str | None = None) -> Path | None:
    """The serving home installed beside `eval_home` (its role file says serving and it has a deploy link), else None."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    home = eval_home.with_name(eval_home.name + SUFFIX)
    try:
        said = (home / "role").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    link = home / "deploy"
    return home if said == paths.SERVING and (link.is_symlink() or link.exists()) else None


def release_of(link: Path) -> Path:
    return Path(os.path.realpath(link))


def linked(eval_home: Path | str | None = None) -> set[Path]:
    """The release the serving home's deploy link names, running or not, for prune to keep."""
    home = serving_home(eval_home)
    return {release_of(home / "deploy")} if home else set()


def behind(release: Path, live: Path) -> int | None:
    """Releases built after `release` up to the live one; None when they are not siblings in one releases directory."""
    from harness import deploy
    if release.parent != live.parent or not release.parent.is_dir():
        return None
    return sum(1 for d in release.parent.iterdir() if d.is_dir() and deploy._order(release) < deploy._order(d) <= deploy._order(live))


def _head(release: Path) -> str:
    from harness import deploy
    return deploy.head_of(release) if release.exists() else ""


def report(eval_home: Path | str | None = None) -> dict | None:
    """Which release the serving home runs against the eval home's, and how far behind; None without a serving home."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    home = serving_home(eval_home)
    if home is None:
        return None
    ran, live = release_of(home / "deploy"), release_of(eval_home / "deploy")
    return {"home": str(home), "release": str(ran), "sha": _head(ran), "live": str(live), "live_sha": _head(live),
            "behind": behind(ran, live), "current": ran == live}


def line(rep: dict) -> str:
    out = f"serving home runs {Path(rep['release']).name} ({rep['sha'][:12] or 'unknown'}), "
    if rep["current"]:
        return out + "the release the eval home serves"
    n = rep["behind"]
    return out + (f"{n} release(s) behind the eval home's {Path(rep['live']).name} ({rep['live_sha'][:12] or 'unknown'})"
                  if n is not None else f"not the eval home's {Path(rep['live']).name}, and not beside it to count")
