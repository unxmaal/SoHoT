"""Which release the split serving home's deploy link names and how far behind the eval home's it is, for prune to keep and the status to show (#2553, #2322)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from harness import paths

SUFFIX = "-serving"


class Unreadable(OSError):
    """The serving home's role file is there and cannot be read, so whether a serving home exists is unknown; callers act on the safe side."""


def serving_home(eval_home: Path | str | None = None) -> Path | None:
    """The serving home installed beside `eval_home` (its role file says serving and it has a deploy link), else None; Unreadable when the role file cannot be read."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    home = eval_home.with_name(eval_home.name + SUFFIX)
    try:
        said = (home / "role").read_text(encoding="utf-8").strip()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise Unreadable(f"{home / 'role'} cannot be read: {exc}") from exc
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


def layout(home: Path) -> str:
    """How the serving home holds its release: a `link` into the eval home's releases, a `checkout` (a git worktree launchd.sh made), or `missing`."""
    link = home / "deploy"
    if link.is_symlink():
        return "link"
    return "checkout" if (link / ".git").exists() else "missing"


class CountFailed(Exception):
    """git could not say how many commits apart two shas are; None from _commits_behind means there is nothing to count."""


def _commits_behind(ran_sha: str, live: Path, live_sha: str) -> int | None:
    """Commits the eval home's live release has that `ran_sha` does not, read where both are reachable (a worktree shares its repo's objects); None when a sha is unknown."""
    if not ran_sha or not live_sha:
        return None
    try:
        got = subprocess.run(["git", "-C", str(live), "rev-list", "--count", f"{ran_sha}..{live_sha}"], capture_output=True,
                             text=True, timeout=30, check=True)
        return int(got.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise CountFailed(f"{type(exc).__name__}: {exc}"[:200]) from exc


def report(eval_home: Path | str | None = None) -> dict | None:
    """Which release the serving home runs against the eval home's, and how far behind; None without a serving home.

    A link is compared by release, a checkout by commit: its directory is never one of the releases."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    try:
        home = serving_home(eval_home)
    except Unreadable as exc:
        return {"unreadable": str(exc)}
    if home is None:
        return None
    ran, live = release_of(home / "deploy"), release_of(eval_home / "deploy")
    sha, live_sha = _head(ran), _head(live)
    kind = layout(home)
    counted, why = None, ""
    if sha != live_sha:
        try:
            counted = _commits_behind(sha, live, live_sha)
        except CountFailed as exc:
            why = str(exc)
    return {"home": str(home), "release": str(ran), "sha": sha, "live": str(live), "live_sha": live_sha, "layout": kind,
            "behind": behind(ran, live), "behind_commits": counted, "behind_error": why,
            "current": ran == live or bool(sha and sha == live_sha)}


def line(rep: dict) -> str:
    if rep.get("unreadable"):
        return f"serving home: {rep['unreadable']}, so whether one exists is unknown and prune keeps every release"
    kind = rep.get("layout", "link")
    what = f"a checkout at {rep['sha'][:12] or 'unknown'}" if kind == "checkout" else f"{Path(rep['release']).name} ({rep['sha'][:12] or 'unknown'})"
    out = f"serving home runs {what}, "
    live = f"{Path(rep['live']).name} ({rep['live_sha'][:12] or 'unknown'})"
    if rep["current"]:
        return out + f"the commit the eval home serves ({live})" if kind == "checkout" else out + "the release the eval home serves"
    if kind == "checkout":
        n = rep.get("behind_commits")
        if rep.get("behind_error"):
            return out + f"not the eval home's {live}, and how far behind could not be counted ({rep['behind_error']})"
        return out + (f"{n} commit(s) behind the eval home's {live}" if n else f"not the eval home's {live}")
    n = rep["behind"]
    return out + (f"{n} release(s) behind the eval home's {live}" if n is not None
                  else f"not the eval home's {Path(rep['live']).name}, and not beside it to count")
