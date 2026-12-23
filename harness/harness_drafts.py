"""A drafted harness declaration for an undeclared GitHub repo: its PyPI pin, a jailed command line, and what a person must still fill (#2587)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

DIR = "harness-drafts"
GITHUB = "https://github.com/"
#: What a draft's jail lets through: the lane's gateway and the run's own directories, nothing else.
JAIL_ENV = {"OPENAI_BASE_URL": "{api_base}", "OPENAI_API_KEY": "none", "XDG_DATA_HOME": "{work}/data", "XDG_CONFIG_HOME": "{work}/cfg"}
UNSET_ARGV = ["{task}"]


class Unreachable(Exception):
    """PyPI could not be asked, which says nothing about whether the project exists."""


def pypi_json(package: str, opener=None) -> dict | None:
    """The PyPI record of a project, None when PyPI has none; Unreachable when it could not answer."""
    from harness import engine_trials
    try:
        with (opener or urllib.request.urlopen)(f"https://pypi.org/pypi/{package}/json", timeout=engine_trials.GH_TIMEOUT_S) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise Unreachable(f"{package}: PyPI answered {exc.code}") from exc
    except (OSError, ValueError) as exc:
        raise Unreachable(f"{package}: {exc}") from exc


def channel(repo: str, pypi=None) -> dict:
    """The PyPI project that links back to `repo` and its exact current release; {} when there is none, Unreachable when PyPI is down."""
    from harness import engine_trials, harnesses
    found = engine_trials.pypi_channel(repo, pypi=pypi or pypi_json)
    return found if found and harnesses._VERSION.fullmatch(found.get("version") or "") else {}


def name_of(repo: str) -> str:
    """The harness name a repo's declaration takes: its last path part, lower case, or "" when that is no valid name."""
    from harness import harnesses
    got = repo.rpartition("/")[2].lower().replace("_", "-").replace(".", "-")
    return got if harnesses._NAME.fullmatch(got) else ""


def declaration(repo: str, found: dict, today: str) -> dict:
    """A harnesses.yaml row for `repo` at the release `found` names; it cannot load until a person fills what `gaps` lists."""
    name = name_of(repo)
    return {"name": name, "note": f"{name}: drafted from {repo}'s PyPI release {found['version']}; a person confirms the command line and output format before it crosses anything",
            "source": GITHUB + repo, "pin": found["version"], "lanes": ["agent"], "runner": "external", "cross": False,
            "external": {"package": found["package"], "entry": found["package"], "resolved_by": today, "format": "",
                         "argv": list(UNSET_ARGV), "env": dict(JAIL_ENV)}}


def gaps(row: dict) -> list[str]:
    """What a person must still settle in a drafted row, by the field it is in."""
    from harness import harnesses
    out = []
    ext = row.get("external") or {}
    if ext.get("format") not in harnesses.TRAJECTORY_FORMATS:
        out.append(f"external.format: one of {', '.join(harnesses.TRAJECTORY_FORMATS)}, or a reader for this harness's output")
    if ext.get("argv") == UNSET_ARGV:
        out.append("external.argv: the command line that runs one task non-interactively with the model at {api_base}")
    out.append("external.entry: the console command the package installs")
    return out


def write(home: Path, row: dict) -> Path:
    """Save the draft under the home's drafts directory for review; a draft already there is kept, so a person's edits stay."""
    import yaml
    path = Path(home) / DIR / f"{row['name']}.yaml"
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"review": gaps(row), "harnesses": [row]}, sort_keys=False), encoding="utf-8")
    return path
