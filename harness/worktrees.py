"""Agent worktrees whose pull request merged or closed, holding no change, no unpushed commit and no untracked file outside tmp/, removed (#2114, #2266)."""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

STEP_TIMEOUT_S = 60.0
REMOVE, KEEP = "remove", "keep"
GH = "gh"
#: Read without taking the index lock an agent at work in that worktree may want.
STATUS = ("git", "--no-optional-locks", "status", "--porcelain")
#: The pull requests read for one branch name, newest first: a name used again shows its open one beside the merged.
PRS_READ = 20


class StepError(RuntimeError):
    pass


@dataclass
class Tree:
    path: Path
    branch: str = ""
    head: str = ""
    main: bool = False
    locked: bool = False
    action: str = KEEP
    why: str = ""
    pr: int | None = None
    scratch: int = 0
    state: str = "merged"


def checkout() -> Path:
    """The checkout whose repository's worktrees are read; tests point this at a scratch repository."""
    from harness import paths
    return paths.REPO


def protected() -> list[Path]:
    """Folders never removed whatever their branch says: the releases, the deploy checkout, the checkout running this."""
    from harness import deploy, paths
    live = paths.DEFAULT_HOME / deploy.releases_dir().name
    return [p for p in (deploy.releases_dir(), live, paths.deploy_checkout(), checkout()) if p is not None]


def _ask(argv: list[str], cwd: Path) -> str:
    what = " ".join(argv[:3])
    try:
        got = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, timeout=STEP_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise StepError(f"{what} did not run: {exc}") from exc
    if got.returncode != 0:
        raise StepError(f"{what} failed (rc {got.returncode}): {(got.stderr or got.stdout).strip()[:200]}")
    return got.stdout


def listed(repo: Path) -> list[Tree]:
    """Every worktree of repo's repository as git lists them: the main checkout first, and marked."""
    out: list[Tree] = []
    for block in _ask(["git", "worktree", "list", "--porcelain"], repo).split("\n\n"):
        got = {k: v for k, _, v in (line.partition(" ") for line in block.splitlines())}
        if "worktree" in got:
            out.append(Tree(Path(got["worktree"]), got.get("branch", "").removeprefix("refs/heads/"),
                            got.get("HEAD", ""), main=not out, locked="locked" in got))
    return out


def _inside(path: Path, root: Path) -> bool:
    return Path(os.path.realpath(path)).is_relative_to(os.path.realpath(root))


def _tracked(path: Path) -> int:
    return len(_ask([*STATUS, "--untracked-files=no"], path).splitlines())


def _dirty(path: Path) -> str:
    """Why path's files keep it: a change to a tracked file, or an untracked one outside tmp/; or ''."""
    changed = _tracked(path)
    if changed:
        return f"{changed} uncommitted change(s) to tracked files"
    rows = [r[3:].strip('"') for r in _ask(STATUS, path).splitlines() if r.startswith("?? ")]
    loose = [r for r in rows if not r.startswith("tmp/")]
    return f"{len(loose)} untracked path(s) outside tmp/: {loose[0]}" if loose else ""


def _pushed(t: Tree) -> bool:
    """Is every commit of t's HEAD on some remote branch."""
    return not _ask(["git", "rev-list", "-n1", "HEAD", "--not", "--remotes"], t.path).strip()


def _local(t: Tree, roots: list[Path]) -> str:
    """Why t stays before any pull request is read, or ''."""
    if t.main:
        return "the main checkout"
    if any(_inside(t.path, r) for r in roots):
        return "a release or the checkout this runs from"
    if not t.branch:
        return "no branch, so no pull request"
    if t.locked:
        return "locked"
    if not t.path.is_dir():
        return "its folder is gone; `git worktree prune` clears the entry"
    return _dirty(t.path)


def _pull(t: Tree, repo: Path) -> str:
    """Why t's pull requests keep it, or '' with t.pr the merged or closed one that holds its HEAD, or that a merge came after."""
    prs = json.loads(_ask([GH, "pr", "list", "--head", t.branch, "--state", "all", "-L", str(PRS_READ), "--json",
                           "number,state,headRefOid,mergedAt,commits"], repo))
    if not prs:
        return "no pull request"
    for p in prs:
        if p["state"] == "OPEN":
            return f"PR #{p['number']} is open"
    merged = [p for p in prs if p["state"] == "MERGED"]
    for p in merged:
        if t.head in _oids(p) or _before(t, p):
            t.pr, t.state = p["number"], "merged"
            return ""
    closed = [p for p in prs if p["state"] == "CLOSED"]
    for p in closed:
        if t.head in _oids(p) or _pushed(t):
            t.pr, t.state = p["number"], "closed"
            return ""
    if merged:
        return f"HEAD {t.head[:12]} was committed after PR #{merged[0]['number']} merged and is not one of its commits"
    return f"unpushed commits: HEAD {t.head[:12]} is on no remote branch and is not a commit of closed PR #{closed[0]['number']}"


def _oids(pr: dict) -> set:
    return {pr.get("headRefOid"), *(c.get("oid") for c in pr.get("commits") or [])}


def _before(t: Tree, pr: dict) -> bool:
    """Was t's HEAD committed by the time pr merged: a rebase pushed from elsewhere leaves such a HEAD behind."""
    at = _ask(["git", "log", "-1", "--format=%cI", "HEAD"], t.path).strip()
    return datetime.fromisoformat(at) <= datetime.fromisoformat(pr["mergedAt"])


def _queued() -> list[dict]:
    """The jobs this machine has pending or running; the work queue is read, never changed (#2424)."""
    from harness import workqueue as wq
    return [*wq.pending(), *wq.running_here()]


def _uses(job: dict, root: Path) -> bool:
    """Does the job run from root, or name a path inside it in its argv."""
    cwd = job.get("cwd") or ""
    if cwd and _inside(Path(cwd), root):
        return True
    here = os.path.realpath(root)
    for arg in map(str, job.get("argv") or []):
        for part in {arg, arg.partition("=")[2]} - {""}:
            if here in part:
                return True
            if not os.path.isabs(part) and cwd and _inside(Path(cwd) / part, root):
                return True
    return False


def _deepest(trees: list[Tree]) -> list[Tree]:
    return sorted(trees, key=lambda t: -len(t.path.parts))


def survey(repo: Path | None = None, roots: list[Path] | None = None, holding=None, queued=None) -> list[Tree]:
    """Every worktree with what prune() would do to it and why. Removes nothing."""
    from harness import holders
    trees = listed(Path(repo or checkout()))
    roots = protected() if roots is None else roots
    for t in trees:
        try:
            t.why = _local(t, roots) or _pull(t, trees[0].path)
        except (StepError, ValueError, KeyError, TypeError) as exc:
            t.why = f"not read: {exc}"
    free = [t for t in trees if not t.why]
    held = (holding or holders.holding)([t.path for t in free]) if free else {}
    try:
        jobs = (_queued if queued is None else queued)() if free else []
    except Exception as exc:  # noqa: BLE001 - an unreadable queue keeps every tree
        jobs = None
        queue_why = f"the work queue was not read: {exc}"
    for t in _deepest(free):
        using = [j for j in jobs or [] if _uses(j, t.path)]
        inner = [o for o in trees if o is not t and o.action == KEEP and _inside(o.path, t.path)]
        if jobs is None:
            t.why = queue_why
        elif using:
            t.why = f"queue job {using[0]['id']} ({using[0]['state']}) runs from it or names a path in it"
        elif held is None:
            t.why = "no way to tell on this platform which live processes run from it"
        elif held.get(t.path):
            t.why = f"{len(held[t.path])} live process(es) run from it: {'; '.join(held[t.path][:3])}"
        elif inner:
            t.why = f"holds the worktree {inner[0].path.name}"
        else:
            try:
                t.scratch = len(_ask([*STATUS, "--ignored"], t.path).splitlines())
            except StepError as exc:
                t.why = f"not read: {exc}"
                continue
            t.action, t.why = REMOVE, f"PR #{t.pr} {t.state}"
    return trees


def prune(repo: Path | None = None, roots: list[Path] | None = None, holding=None, queued=None) -> list[Tree]:
    """survey(), then each worktree it marks goes: the folder, its untracked scratch and the git entry. The branch stays."""
    trees = survey(repo, roots, holding, queued)
    for t in _deepest([t for t in trees if t.action == REMOVE]):
        try:
            changed = _dirty(t.path)
            if changed:
                raise StepError(f"{changed} since it was read")
            _ask(["git", "worktree", "remove", "--force", str(t.path)], trees[0].path)
        except StepError as exc:
            t.action, t.why = KEEP, f"not removed: {exc}"
    return trees


def lines(trees: list[Tree], pruned: bool) -> list[str]:
    """The count, then one line a worktree: what became of it and why; untracked scratch that went with it is named."""
    gone, kept = ("removed", "kept") if pruned else ("would remove", "keep")
    n = sum(t.action == REMOVE for t in trees)
    out = [f"  agent worktrees: {gone} {n}, {kept} {len(trees) - n}"]
    for t in trees:
        verb = gone if t.action == REMOVE else "kept"
        scratch = f"; {t.scratch} ignored path(s) {'went' if pruned else 'go'} with it" if t.scratch else ""
        out.append(f"    {verb} {t.path} [{t.branch or 'detached'}]: {t.why}{scratch if t.action == REMOVE else ''}")
    return out


def sweep(say=print) -> dict:
    """The loop's disk step: prune() from the live home only, every worktree reported. Never raises."""
    from harness import monitor
    if not monitor.live_home():
        got = {"skipped": "this is not the live home"}
    else:
        try:
            trees = prune()
            got = {"removed": [str(t.path) for t in trees if t.action == REMOVE],
                   "kept": [str(t.path) for t in trees if t.action == KEEP]}
        except (StepError, OSError) as exc:
            got = {"skipped": str(exc)}
    for line in [f"  agent worktrees not pruned: {got['skipped']}"] if "skipped" in got else lines(trees, True):
        say(line)
    return got
