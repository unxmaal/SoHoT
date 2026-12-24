"""Deploy only a main commit whose tree the local gate passed; no verdict yet waits for the local gate, never for GitHub. #870, #2110, #2442.

scripts/launchd.sh deploy runs this as a file with the commit it is about to check out, so it
imports nothing outside the stdlib. Exit 0 lets the deploy go ahead; anything else refuses it.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

#: The commit status context the local merge gate posts; its description starts with the tree it tested. #2110
GATE = "local-gate"
OVERRIDE = "LH_DEPLOY_UNCHECKED"
GH_TIMEOUT_S = 60.0
OK, REFUSED = 0, 1
PASSED, FAILED, WAITING, NONE = "passed", "failed", "waiting", "none"
#: How judge() accepted a sha.
BY_GATE = "gate"
_PR = re.compile(r"\(#(\d+)\)\s*$|^Merge pull request #(\d+)")


class GhError(RuntimeError):
    pass


def _gh(argv: list[str], cwd: str | None = None) -> str:
    try:
        got = subprocess.run(["gh", *argv], cwd=cwd, capture_output=True, text=True, timeout=GH_TIMEOUT_S)
    except FileNotFoundError as exc:
        raise GhError("gh is not installed or not on PATH") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise GhError(f"gh {argv[0]} {argv[1]} did not run: {exc}") from exc
    if got.returncode != 0:
        why = (got.stderr or got.stdout or "").strip()[:300]
        raise GhError(f"gh {argv[0]} {argv[1]} failed (rc {got.returncode}): {why}. Is `gh auth status` logged in?")
    return got.stdout


def _git(argv: list[str], repo=None, timeout: float = GH_TIMEOUT_S) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *(["-C", str(repo)] if repo else []), *argv], capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        left = getattr(exc, "stderr", None)
        left = (left.decode("utf-8", "replace") if isinstance(left, bytes) else (left or "")).strip()
        what = f"timed out after {timeout:.0f}s" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
        raise GhError(f"git {' '.join(argv[:2])} did not run: {what}{': ' + left if left else ''}") from exc


#: Closes the description of a verdict reached on the tests a pull request's changes reach, which names no tree main may deploy. #2263
CHANGED_NOTE = "(changed tests)"


def stamp(tree: str) -> str:
    """How a gate status names the tree it tested."""
    return f"tree {tree}"


def gated(sha: str, gh=None, repo=None, git=None) -> tuple[str, str]:
    """(state, why) of the newest local-gate status naming sha's own tree, on sha or on its pull request's head. #2110"""
    gh = gh or _gh
    git = git or _git
    def out(*argv: str) -> str:
        got = git(list(argv), repo)
        if got.returncode != 0:
            raise GhError(f"git {argv[0]} failed: {(got.stderr or got.stdout).strip()[:200]}")
        return got.stdout.strip()
    tree = out("rev-parse", f"{sha}^{{tree}}")

    def heads():
        yield sha
        m = _PR.search(out("log", "-1", "--format=%s", sha))
        if m:
            ref = f"refs/merge-gate/pr/{m.group(1) or m.group(2)}"
            out("fetch", "-q", "--no-tags", "origin", f"+refs/pull/{m.group(1) or m.group(2)}/head:{ref}")
            yield out("rev-parse", f"{ref}^{{commit}}")
    for head in heads():
        for s in json.loads(gh(["api", f"repos/{{owner}}/{{repo}}/commits/{head}/statuses?per_page=100"]) or "[]"):
            said = s.get("description") or ""
            if s.get("context") == GATE and said.split()[:2] == ["tree", tree]:
                if s.get("state") == "success" and said.endswith(CHANGED_NOTE):
                    break
                state = {"success": PASSED, "pending": WAITING}.get(s.get("state"), FAILED)
                return state, f"{GATE} is {s.get('state')} for tree {tree[:12]}, posted on {head[:12]}"
    return NONE, f"no {GATE} status names {sha[:12]}'s tree {tree[:12]}"


def judge(sha: str, gh=None, repo=None, git=None) -> tuple[bool, str, str]:
    """(deployable, why, BY_GATE or '') for `sha`: the local gate's verdict on its tree; none yet or pending waits. #2442"""
    try:
        state, why = gated(sha, gh, repo, git)
    except GhError as exc:
        return False, f"cannot read the {GATE} status of {sha[:12]}: {exc}", ""
    except (ValueError, LookupError, TypeError, AttributeError) as exc:
        return False, f"the {GATE} status of {sha[:12]} is unreadable: {exc}", ""
    if state == PASSED:
        return True, why, BY_GATE
    if state in (WAITING, NONE):
        return False, f"waiting for the local gate: {why}", ""
    return False, why, ""


def verdict(sha: str, gh=None, repo=None, git=None) -> tuple[bool, str]:
    """(deployable, why) for `sha`."""
    ok, why, _ = judge(sha, gh, repo, git)
    return ok, why


def check(sha: str, environ=None, gh=None, err=None, repo=None, git=None) -> int:
    """Print the verdict on stderr and return the exit status; OVERRIDE=1 deploys anyway, loudly."""
    environ = os.environ if environ is None else environ
    err = sys.stderr if err is None else err
    if environ.get(OVERRIDE) == "1":
        print(f"WARNING: {OVERRIDE}=1, deploying {sha[:12]} WITHOUT checking that the {GATE} passed for it", file=err)
        return OK
    ok, why = verdict(sha, gh, repo, git)
    if ok:
        print(f"deploy guard: {why}", file=err)
        return OK
    print(f"REFUSING to deploy: {why}", file=err)
    print(f"To deploy it anyway, deliberately: {OVERRIDE}=1 ./scripts/launchd.sh install", file=err)
    return REFUSED


def main(argv: list[str]) -> int:
    if len(argv) not in (1, 2):
        print("usage: deploy_guard.py SHA [REPO_DIR]", file=sys.stderr)
        return 2
    cwd = argv[1] if len(argv) == 2 else None
    return check(argv[0], gh=lambda a: _gh(a, cwd=cwd), repo=cwd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
