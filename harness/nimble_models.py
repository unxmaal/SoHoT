"""Where the nimble engine's merged checkpoints live, and which are there; the old home location is still read. #2499."""
from __future__ import annotations

import json
import os
from pathlib import Path

from harness import env, paths

VAR = "NIMBLE_MODELS"
HOME_VAR = "NIMBLE_HOME"
DIRNAME = "nimble-models"
#: The Entry kind and downloads kind of a merged checkpoint.
KIND = "merged"
READY = "READY.json"


def models_dir() -> Path:
    """NIMBLE_MODELS, else beside the weights root."""
    raw = (os.environ.get(VAR) or "").strip()
    return Path(raw).expanduser() if raw else env.beside() / DIRNAME


def legacy_dir() -> Path:
    """Where checkpoints were merged before they moved, under the harness home."""
    raw = (os.environ.get(HOME_VAR) or "").strip()
    return (Path(raw).expanduser() if raw else paths.home() / "nimble") / "models"


def roots() -> list[Path]:
    """Every directory that may hold a checkpoint, the current one first."""
    out: list[Path] = []
    for p in (models_dir(), legacy_dir()):
        if p not in out:
            out.append(p)
    return out


def dir_name(repo: str, revision: str) -> str:
    return f"{repo.rsplit('/', 1)[-1]}-{revision}"


def find(repo: str, revision: str, where=None) -> Path | None:
    """The finished checkpoint of `repo` at `revision` in the first of `where` (default roots()) that has one."""
    for root in where or roots():
        p = Path(root) / dir_name(repo, revision)
        if (p / READY).is_file():
            return p
    return None


def checkpoints(where=None) -> list[tuple[Path, dict]]:
    """(dir, its READY.json) for every finished checkpoint under `where` (default roots())."""
    out = []
    for root in where or roots():
        if not Path(root).is_dir():
            continue
        for d in sorted(Path(root).iterdir()):
            ready = d / READY
            if d.is_dir() and not d.is_symlink() and ready.is_file():
                try:
                    out.append((d, json.loads(ready.read_text(encoding="utf-8"))))
                except (OSError, ValueError):
                    out.append((d, {}))
    return out


if __name__ == "__main__":
    env.guard()
    print(models_dir())
