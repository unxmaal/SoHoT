"""Which release the split serving home's deploy link names and how far behind the eval home's it is, for prune to keep and the status to show (#2553, #2322)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from harness import deploy_switch, paths

SUFFIX = "-serving"
#: The outcomes of a recorded move of the serving link that is not finished: a run died, or its release was kept or broken.
OPEN = ("", "kept", "broken")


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


def record(home: Path) -> dict:
    """The last move of the serving link: its target, previous, stage and outcome; {} when it never moved."""
    try:
        got = json.loads((home / deploy_switch.SERVING_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def previous_of(home: Path) -> Path:
    """The release a move of the serving link would go back to: the one it runs, or while a move of it is unfinished the one that verified before it."""
    ran, rec = release_of(home / "deploy"), record(home)
    if rec.get("outcome", "") in OPEN and rec.get("previous") and rec.get("target") and release_of(Path(rec["target"])) == ran:
        return release_of(Path(rec["previous"]))
    return ran


def linked(eval_home: Path | str | None = None) -> set[Path]:
    """The releases prune keeps for the serving home: the one its link names, running or not, and an unfinished move's previous and target."""
    home = serving_home(eval_home)
    if not home:
        return set()
    out = {release_of(home / "deploy")}
    rec = record(home)
    if rec and rec.get("outcome", "") in OPEN:
        out |= {release_of(Path(rec[k])) for k in ("previous", "target") if rec.get(k)}
    return out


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
    rec = record(home)
    return {"home": str(home), "release": str(ran), "sha": _head(ran), "live": str(live), "live_sha": _head(live),
            "behind": behind(ran, live), "current": ran == live,
            "interrupted": rec if rec and rec.get("stage") and not rec.get("outcome") else None}


def line(rep: dict) -> str:
    out = f"serving home runs {Path(rep['release']).name} ({rep['sha'][:12] or 'unknown'}), "
    if rep["current"]:
        out += "the release the eval home serves"
    else:
        n = rep["behind"]
        out += (f"{n} release(s) behind the eval home's {Path(rep['live']).name} ({rep['live_sha'][:12] or 'unknown'})"
                if n is not None else f"not the eval home's {Path(rep['live']).name}, and not beside it to count")
        out += ": soh deploy serving-update moves it"
    if rep.get("interrupted"):
        out += f"; a move to {Path(str(rep['interrupted'].get('target', ''))).name} stopped at {rep['interrupted'].get('stage', '')}"
    return out
