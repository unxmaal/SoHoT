"""The local merge gate: test a pull request's head merged onto main in a clean worktree and post the verdict as a commit status (#2110)."""
from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness import data_roots
from harness import deploy_guard as guard
from harness import paths
from harness import proc_identity

#: A pass tests trees for this long, then leaves the rest queued and gives the cpu slot up; main's tip is still tested. #2622
PASS_BUDGET_S = 7200.0

#: One `git worktree add` or `remove` of the gate's tree; a full checkout under load outran the network timeout. #2578
WORKTREE_TIMEOUT_S = 1800.0

#: A `--pr` call waits this long for the lock another pass holds, polling at LOCK_POLL_S, then reports the verdict its tree has. #2206
LOCK_POLL_S = 5.0
WAIT_S = 14400.0
#: The least a step is given; a step with no history gets exactly this. #2606
STEP_TIMEOUT_S = 3600.0
#: The most a step is given, whatever its history says. #2606
STEP_CEILING_S = 14400.0
#: A step is given this many times the longest of its recent passing runs. #2606
STEP_MARGIN = 3.0
#: How many passing runs of each step are kept to size its budget from. #2606
STEP_HISTORY = 10
#: A step cut for time is given this many times the budget it was cut at, up to STEP_CEILING_S, until it passes. #2625
STEP_GROWTH = 2.0
#: The passing time kept for a `make test-changed` that ran the whole suite, which a step with no history of its own may borrow. #2625
WHOLE_TEST_CHANGED = "make test-changed (whole suite)"
#: Steps that run the whole suite, as the steps whose passing times a step with no history of its own borrows. #2625
SAME_SUITE = {"make test-postgres": (WHOLE_TEST_CHANGED, "make check")}
MAIN_WAIT_S = 3600.0
#: A pull request this old is tested in order of age whatever it selects, so shortest-first never starves a long suite. #2614
AGE_CAP_S = 10800.0
#: A label that puts a pull request first, as `soh merge-gate --pr N --first` does. #2614
FIRST_LABEL = "gate:first"
CONTEXT = guard.GATE
#: Who a queued pass says asked for it; one waits or runs at a time.
REQUESTER = "merge-gate"
PENDING, SUCCESS, FAILURE, ERROR = "pending", "success", "failure", "error"
#: What a pass ran: the whole suite, or the tests a pull request's changes reach. #2263
FULL, CHANGED = "full", "changed"
#: A verdict on a tree that stands until the tree changes; a pending or errored one is tested again.
FINAL = (SUCCESS, FAILURE)
#: GitHub cuts a status description here.
DESCRIPTION_MAX = 140
#: The suite's xdist workers on a machine that is doing other work. #1722
MAKE = ("make", "PYTEST_N=6")
#: The steps whose make target runs pytest; each gets a basetemp of its own, removed when it ends. #2626
PYTEST_STEPS = ("make check", "make test-changed", "make test-postgres")
#: Passes that start a tree and die before its verdict, after which the poll stops queueing another for it. #2140
RETRY_MAX = 3
#: What a pass records in its gate directory so a later pass can tell it is gone, and what names a gate directory. #2569
OWNER = "owner.json"
_GATE_DIR = re.compile(r"^[0-9a-f]{12}$")
#: A postmaster started within this many seconds of the time its pid file records is that postmaster.
PG_START_SLACK_S = 5.0
KILL_GRACE_S = 10.0
_SEAM = re.compile(r"^\s*seam='(.+)'\s*$", re.M)


#: A `--pr` call that has no verdict after this long says where its tree stands in the queue and returns; an agent's tool call is cut at 600 s. #2263
CALL_WAIT_S = 480.0
VERDICT_POLL_S = 20.0
TIMES_KEPT = 20
#: What one tree takes when this machine has not yet recorded any.
GUESS_TREE_S = 600.0
STILL_QUEUED = 75


class LockHeld(RuntimeError):
    """A pass asked for by name found the lock held and its holder did not let go in the wait."""


class GateError(RuntimeError):
    pass


class StepTimeout(GateError):
    """A step ran past its budget: the tree was not tested, which is not the same as the tree failing. #2606"""


def root() -> Path:
    d = paths.home() / "merge-gate"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _out(repo, *argv: str, timeout: float | None = None) -> str:
    got = guard._git(list(argv), repo, **({} if timeout is None else {"timeout": timeout}))
    if got.returncode != 0:
        raise GateError(f"git {' '.join(argv[:2])} failed: {(got.stderr or got.stdout).strip()}")
    return got.stdout.strip()


def _note(head: str, text: str) -> None:
    """Append a line to the gate log of `head`, whole: the posted status is cut to DESCRIPTION_MAX, the log is not."""
    with open(log_path(head), "a", encoding="utf-8") as f:
        f.write(f"{text}\n")


def candidates(gh) -> list[dict]:
    """Open pull requests on main to test: not a draft, and from this repository, so a fork's code never runs here."""
    rows = json.loads(gh(["pr", "list", "--state", "open", "--base", "main", "--limit", "200",
                          "--json", "number,headRefOid,isCrossRepository,isDraft,labels"]) or "[]")
    return [r for r in rows if r.get("isCrossRepository") is False and r.get("isDraft") is False]


def merged(repo, base: str, head: str) -> str:
    """The tree of `head` merged onto `base`; '' when they conflict."""
    got = guard._git(["merge-tree", "--write-tree", base, head], repo)
    if got.returncode not in (0, 1):
        raise GateError(f"git merge-tree failed: {(got.stderr or got.stdout).strip()[:200]}")
    return got.stdout.split()[0] if got.returncode == 0 else ""


def verdict(head: str, key: str, gh) -> str:
    """The state of the newest gate status on `head` when it names `key`; '' when it names another tree or there is none."""
    for s in json.loads(gh(["api", f"repos/{{owner}}/{{repo}}/commits/{head}/statuses?per_page=100"]) or "[]"):
        if s.get("context") == CONTEXT:
            return (s.get("state") or "") if (s.get("description") or "").startswith(f"{key} ") else ""
    return ""


def _open_path() -> Path:
    return root() / "open.json"


def opened() -> dict:
    """{head: {"text", "tries"}} for each pending status this machine posted that no final verdict has replaced."""
    try:
        got = json.loads(_open_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {"": {"text": "the record of pending verdicts is unreadable", "tries": 0}}
    return got if isinstance(got, dict) else {"": {"text": "the record of pending verdicts is unreadable", "tries": 0}}


def _track(head: str, state: str, text: str, started: bool = False) -> None:
    from harness import atomic_file
    rows = opened()
    if state == PENDING:
        rows[head] = {"text": text, "tries": rows.get(head, {}).get("tries", 0) + (1 if started else 0)}
    else:
        rows.pop(head, None)
    tmp = _open_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, sort_keys=True), encoding="utf-8")
    atomic_file.replace(tmp, _open_path())


def _again_path() -> Path:
    return root() / "again"


def _holder() -> bool:
    from harness import exclusive
    return exclusive._taken(root() / "lock")


def stranded() -> dict:
    """The pending statuses no pass is working on: a pass that held the lock died, or one that found it held has nobody to run for it."""
    if _holder():
        return {}
    got = dict(opened())
    if _again_path().exists():
        got.setdefault("", {"text": "a pass found the lock held and the holder is gone", "tries": 0})
    return got


def post(head: str, state: str, text: str, gh, started: bool = False) -> None:
    gh(["api", "-X", "POST", f"repos/{{owner}}/{{repo}}/statuses/{head}", "-f", f"state={state}",
        "-f", f"context={CONTEXT}", "-f", f"description={text[:DESCRIPTION_MAX]}"])
    _track(head, state, text, started)


#: Named refs the gate fetches into: FETCH_HEAD is shared by every git process in the repo, so a concurrent fetch rewrites it. #2627
MAIN_REF = "refs/merge-gate/main"
PR_REF = "refs/merge-gate/pr"


def plan(repo, pr: dict | None, gh) -> dict:
    """What testing `pr` (None: main's own tip) tests now: head, base, the merged tree, and whether that tree has its verdict."""
    _out(repo, "fetch", "-q", "--no-tags", "origin", f"+refs/heads/main:{MAIN_REF}")
    main = _out(repo, "rev-parse", f"{MAIN_REF}^{{commit}}")
    if pr is None:
        tree = _out(repo, "rev-parse", f"{main}^{{tree}}")
        state = {guard.PASSED: SUCCESS, guard.FAILED: FAILURE}.get(guard.gated(main, gh, repo)[0], "")
        return {"pr": None, "head": main, "base": _out(repo, "rev-parse", f"{main}^"), "tree": tree,
                "key": guard.stamp(tree), "state": state,
                "since": int(_out(repo, "log", "-1", "--format=%ct", main))}
    head = pr["headRefOid"]
    _out(repo, "fetch", "-q", "--no-tags", "origin", f"+refs/pull/{pr['number']}/head:{PR_REF}/{pr['number']}")
    tree = merged(repo, main, head)
    key = guard.stamp(tree) if tree else f"conflict {main}"
    since = int(_out(repo, "log", "-1", "--format=%ct", head))
    return {"pr": pr, "head": head, "base": main, "tree": tree, "key": key, "state": verdict(head, key, gh), "since": since}


def _env(home: Path) -> dict:
    """The suite's environment: CI's SQLite store on a scratch home, and nothing of the queue job that runs it."""
    from harness import store
    from harness import workqueue as wq
    drop = (wq.JOB_ENV, wq.ITEM_ENV, "VIRTUAL_ENV", paths.MACHINE_ENV, paths.MACHINE_FOR_ENV, paths.MACHINE_STORE_ENV)
    return data_roots.apply({k: v for k, v in os.environ.items() if k not in drop},
                            {**data_roots.scratch_env(home, "gate"), store.BACKEND_ENV: "sqlite"})


def log_path(head: str) -> Path:
    """Where a pass writes the output of every step it runs on `head`; it outlives the pass's worktree."""
    return root() / f"{head[:12]}.log"


def shown(path: Path, home: Path | None = None) -> str:
    """`path` as a status description names it: under the user's home, `~/...`."""
    try:
        return "~/" + path.relative_to(home or Path.home()).as_posix()
    except ValueError:
        return str(path)


def _signal_alone(proc: subprocess.Popen, sig: int) -> None:
    """The group would not take the signal (macOS answers EPERM for a group whose leader has gone or that holds a process it may not signal); the child alone is tried and its answer ignored. #2620"""
    try:
        proc.send_signal(sig)
    except OSError:
        return


def _end(proc: subprocess.Popen) -> None:
    """Stop a step and everything it started: its group asked to end, then made to."""
    if sys.platform == "win32":
        proc.kill()
    else:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            except PermissionError:
                _signal_alone(proc, sig)
            try:
                proc.wait(KILL_GRACE_S)
            except subprocess.TimeoutExpired:
                continue
    try:
        proc.wait(KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        return


def _step_name(argv: list[str]) -> str:
    """A step as its history and its status name it: its words without the settings (`make test-postgres`)."""
    return " ".join([w for w in argv if "=" not in w and not w.startswith("-")][:3])


def _steps_path() -> Path:
    return root() / "steps.json"


def step_times() -> dict[str, list[float]]:
    """Wall seconds of the last passing runs of each step this machine ran, oldest first."""
    try:
        got = json.loads(_steps_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(got, dict):
        return {}
    return {k: [float(x) for x in v if isinstance(x, (int, float))] for k, v in got.items() if isinstance(v, list)}


def _cuts_path() -> Path:
    return root() / "step_cuts.json"


def step_cuts() -> dict[str, float]:
    """The budget each step was last cut at and has not passed since. #2625"""
    try:
        got = json.loads(_cuts_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(got, dict):
        return {}
    return {k: float(v) for k, v in got.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def _write(path: Path, rows: dict) -> None:
    from harness import atomic_file
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, sort_keys=True), encoding="utf-8")
    atomic_file.replace(tmp, path)


def _stepped(name: str, seconds: float) -> None:
    from harness import cuts
    rows = step_times()
    kept = [*rows.get(name, []), round(seconds)]
    if len(kept) > STEP_HISTORY:
        cuts.cut("merge_gate_step_history", f"older passing runs of {name}", kept=STEP_HISTORY, dropped=len(kept) - STEP_HISTORY)
    rows[name] = kept[-STEP_HISTORY:]
    _write(_steps_path(), rows)
    cut = step_cuts()
    if cut.pop(name, None) is not None:
        _write(_cuts_path(), cut)


def _cut_at(name: str, budget: float) -> None:
    """Record that `name` ran out of time at `budget` seconds. #2625"""
    _write(_cuts_path(), {**step_cuts(), name: budget})


def step_budget(name: str) -> float:
    """Seconds `name` may run, between STEP_TIMEOUT_S and STEP_CEILING_S.

    STEP_MARGIN times its longest recent passing run; STEP_GROWTH times the budget it was last cut at if that is more; with neither, STEP_MARGIN times the longest passing run of a step that runs the same suite. #2606 #2625
    """
    from harness import cuts
    times = step_times()
    seen = times.get(name) or []
    if not seen:
        seen = [t for other in SAME_SUITE.get(name, ()) for t in times.get(other, [])]
    margin = STEP_MARGIN * max(seen) if seen else 0.0
    grown = STEP_GROWTH * step_cuts().get(name, 0.0)
    want = max(margin, grown)
    ceiling = max(STEP_CEILING_S, STEP_TIMEOUT_S)
    if want > ceiling:
        knob = "merge_gate_step_growth" if grown > margin else "merge_gate_step_ceiling"
        cuts.cut(knob, f"the budget of {name}", kept=int(ceiling), dropped=int(want - ceiling))
    return max(STEP_TIMEOUT_S, min(want, ceiling))


def _run(argv: list[str], cwd: Path, env: dict, capture: bool = False, log: Path | None = None) -> tuple[int, str]:
    from harness import cuts
    began = time.monotonic()
    name = _step_name(argv)
    budget = step_budget(name)
    sink = open(log, "a", encoding="utf-8") if log else None
    if sink:
        sink.write(f"$ {' '.join(argv)}\n")
        sink.flush()
    proc = None
    try:
        with cuts.timeout("merge_gate_step_timeout", " ".join(argv[:3])):
            proc = subprocess.Popen(argv, cwd=str(cwd), env=env, text=True, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE if capture else sink, stderr=sink,
                                    start_new_session=sys.platform != "win32")
            out, _ = proc.communicate(timeout=budget)
    except subprocess.TimeoutExpired:
        _end(proc)
        try:
            _cut_at(name, budget)
        except OSError as exc:
            if sink:
                sink.write(f"-> the cut was not recorded: {exc}\n")
        if sink:
            sink.write(f"-> timed out after {budget:.0f}s\n")
        raise StepTimeout(f"{name} timed out after {budget:.0f}s") from None
    except BaseException:
        if proc is not None:
            _end(proc)
        raise
    finally:
        if sink:
            sink.close()
    took = time.monotonic() - began
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"{out or ''}-> rc {proc.returncode} in {took:.0f}s\n")
    if proc.returncode == 0:
        _stepped(name, took)
    return proc.returncode, out or ""


@contextlib.contextmanager
def _basetemp(work: Path, argv: list[str], env: dict):
    """The environment `argv` runs in; a pytest step gets `--basetemp` in the gate's directory, removed whether the step passes, fails or is cut. #2626"""
    name = _step_name(argv)
    if name not in PYTEST_STEPS:
        yield env
        return
    path = work.parent / f"pytest-{name.split()[-1]}"
    shutil.rmtree(path, ignore_errors=True)
    opts = " ".join(w for w in (env.get("PYTEST_ADDOPTS", ""), f"--basetemp={shlex.quote(str(path))}") if w)
    try:
        yield {**env, "PYTEST_ADDOPTS": opts}
    finally:
        shutil.rmtree(path, ignore_errors=True)


def suite(work: Path, base: str, home: Path, run=None, log: Path | None = None, full: bool = True) -> tuple[str, str]:
    """('', scope) when the registration ratchets, the suite, the Postgres suite a store change needs and the changed functions' mutation run pass in `work`; else (the step that did not, scope).

    A pull request's tree runs the tests its changes reach (`make test-changed`, the whole suite when a shared file changed), main's tip the whole suite. #2263
    """
    env = _env(home)
    def go(argv, capture=False):
        with _basetemp(work, list(argv), env) as step_env:
            return (run or functools.partial(_run, log=log))(list(argv), work, step_env, capture)
    if go([*MAKE, "precheck"])[0]:
        return "make precheck", FULL
    if full:
        scope = FULL
        if go([*MAKE, "check"])[0]:
            return "make check", scope
    else:
        if go(["make", "lint"])[0]:
            return "make lint", CHANGED
        began = time.monotonic()
        if go([*MAKE, "test-changed", f"BASE={base}"])[0]:
            return "make test-changed", CHANGED
        scope = CHANGED if (work / ".logs" / "changed-tests.txt").exists() else FULL
        if scope == FULL:
            _stepped(WHOLE_TEST_CHANGED, time.monotonic() - began)
    changed = _out(work, "diff", "--name-only", f"{base}...HEAD").splitlines()
    seam = _SEAM.search((work / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    if seam is None or any(re.search(seam.group(1), f) for f in changed):
        if go([*MAKE, "test-postgres"])[0]:
            return "make test-postgres", scope
    rc, listed = go(["uv", "run", "python", "-m", "tests.gauntlet.mutation", "changed", "--base", base], capture=True)
    if rc:
        return "the mutation plan", scope
    for line in listed.splitlines():
        module, _, fns = line.partition("\t")
        if not module.strip():
            continue
        args = " ".join(["--module", module.strip(), *(w for f in fns.split() for w in ("--function", f))])
        if go(["make", "mutation", f"MUTATION_ARGS={args}"])[0]:
            return f"mutation of {module.strip()}", scope
    return "", scope


def _clear_tree(repo, work: Path) -> None:
    """Remove the gate's worktree whatever state it is in: a checkout killed half way leaves it locked, which a single --force leaves alone. #2578"""
    tree = work / "tree"
    try:
        got = guard._git(["worktree", "remove", "-f", "-f", str(tree)], repo, timeout=WORKTREE_TIMEOUT_S)
    except guard.GhError as exc:
        got = None
        if isinstance(exc.__cause__, subprocess.TimeoutExpired):
            _cut("remove")
    shutil.rmtree(tree, ignore_errors=True)
    if got is None or got.returncode != 0:
        guard._git(["worktree", "unlock", str(tree)], repo)
    guard._git(["worktree", "prune"], repo)


def _cut(verb: str) -> None:
    from harness import cuts
    cuts.cut("merge_gate_worktree_timeout", f"git worktree {verb}", kept=0, dropped=1)


def _clear(repo, work: Path) -> None:
    _clear_tree(repo, work)
    shutil.rmtree(work, ignore_errors=True)


def _add(repo, work: Path, commit: str, head: str) -> None:
    """Check the commit out into the gate's worktree; a failed add is cleared and tried once more, and both causes reach the log. #2578"""
    for attempt in (1, 2):
        try:
            _out(repo, "worktree", "add", "-q", "--detach", str(work / "tree"), commit, timeout=WORKTREE_TIMEOUT_S)
            return
        except (GateError, guard.GhError) as exc:
            _note(head, f"-> try {attempt} of 2: {exc}")
            if isinstance(getattr(exc, "__cause__", None), subprocess.TimeoutExpired):
                _cut("add")
            if attempt == 2:
                raise
            _clear_tree(repo, work)


def _stop_cluster(work: Path, home: Path, log: Path | None = None, script: Path | None = None) -> None:
    """Stop the test Postgres a pass started under its own scratch home; never the shared one, and never a reason to fail the pass. #2216"""
    script = script or work / "tree" / "scripts" / "test-pg.sh"
    if not (home / "test-pg" / "data" / "postmaster.pid").exists() or not script.exists():
        return
    env = {k: v for k, v in _env(home).items() if not k.startswith("SOHOT_TEST_PG")}
    try:
        subprocess.run(["bash", str(script), "stop"], cwd=str(work / "tree"), env=env, timeout=60, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        if log:
            with open(log, "a", encoding="utf-8") as f:
                f.write(f"-> the test cluster did not stop: {exc}\n")


def _owner_gone(work: Path) -> bool:
    """Whether the pass that made `work` is proved gone; a directory with no record is a pass from before there were records, gone as the lock the caller holds says."""
    try:
        rec = json.loads((work / OWNER).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    return isinstance(rec, dict) and proc_identity.same(rec) is False


def _postmaster(work: Path) -> int | None:
    """The pid of the live test Postgres whose data directory is inside `work`; 0 when none is, None when that cannot be told."""
    try:
        lines = (work / "home" / "test-pg" / "data" / "postmaster.pid").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return 0
    except OSError:
        return None
    try:
        pid, data, epoch = int(lines[0]), Path(lines[1]), float(lines[2])
    except (IndexError, ValueError):
        return None
    if not Path(os.path.realpath(data)).is_relative_to(work.resolve()):
        return 0
    alive = proc_identity.alive(pid)
    if alive is not True:
        return 0 if alive is False else None
    began = proc_identity.began(pid)
    if began is None:
        return None
    return pid if abs(began - epoch) <= PG_START_SLACK_S else 0


def _mine(repo, work: Path) -> bool:
    """Stop the test Postgres left in `work`; whether none runs there any more."""
    pid = _postmaster(work)
    if pid is None:
        return False
    if pid:
        tree_script = work / "tree" / "scripts" / "test-pg.sh"
        _stop_cluster(work, work / "home", script=tree_script if tree_script.exists() else Path(repo) / "scripts" / "test-pg.sh")
        return proc_identity.alive(pid) is False
    return True


def _worktree_paths(repo) -> list[tuple[Path, bool]]:
    """(path, locked) of each worktree entry the repository records."""
    got = guard._git(["worktree", "list", "--porcelain"], repo)
    rows: list[tuple[Path, bool]] = []
    for line in got.stdout.splitlines():
        if line.startswith("worktree "):
            rows.append((Path(line[len("worktree "):]), False))
        elif line.startswith("locked") and rows:
            rows[-1] = (rows[-1][0], True)
    return rows


def collect(repo) -> list[str]:
    """Remove what a pass killed harder than it could clean up left under the gate root: each directory whose owner is gone, its test Postgres, and the worktree entries (locked ones too) whose directory is gone. #2569

    Only a pass that holds the lock calls it, so no other pass runs; a directory whose recorded owner cannot be shown dead, or whose server will not stop, stays.
    """
    base, done, stayed = root().resolve(), [], []
    for work in sorted(base.iterdir()):
        if not (work.is_dir() and _GATE_DIR.match(work.name)):
            continue
        if not _owner_gone(work):
            stayed.append(work.name)
        elif not _mine(repo, work):
            stayed.append(work.name)
        else:
            guard._git(["worktree", "remove", "--force", "--force", str(work / "tree")], repo)
            shutil.rmtree(work, ignore_errors=True)
            done.append(work.name)
    stale = [p for p, locked in _worktree_paths(repo) if base in p.resolve().parents and not p.exists()]
    for p in stale:
        guard._git(["worktree", "unlock", str(p)], repo)
    if stale:
        guard._git(["worktree", "prune"], repo)
    if not done and not stale:
        return []
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} collected {len(done)} abandoned gate directories ({', '.join(done) or 'none'}), {len(stale)} stale worktree entries"
    if stayed:
        line += f"; left {', '.join(stayed)}"
    with open(base / "pass.log", "a", encoding="utf-8") as out:
        out.write(line + "\n")
    return [line]


@contextlib.contextmanager
def _terminable():
    """A pass told to stop ends by raising, so the cleanup in `tested` runs; a kill nothing can catch is `collect`'s."""
    if sys.platform == "win32" or threading.current_thread() is not threading.main_thread():
        yield
        return
    def die(signum, frame):
        raise SystemExit(128 + signum)
    wanted = [signal.SIGTERM, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])]
    before = {n: signal.signal(n, die) for n in wanted}
    try:
        yield
    finally:
        for n, was in before.items():
            signal.signal(n, was if was is not None else signal.SIG_DFL)


def tested(repo, item: dict, run=None) -> tuple[str, str]:
    """Run the suite on the item's tree in a fresh worktree whose commit has base and head as parents; ('', scope) when it passed."""
    if guard._git(["merge-base", "--is-ancestor", item["base"], MAIN_REF], repo).returncode != 0:
        raise GateError(f"base {item['base'][:12]} is not on main's fetched tip; not testing {item['head'][:12]} on it")
    work = root() / item["head"][:12]
    _clear(repo, work)
    log_path(item["head"]).unlink(missing_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    (work / OWNER).write_text(json.dumps(proc_identity.identity(os.getpid())), encoding="utf-8")
    commit = _out(repo, "-c", "user.name=merge-gate", "-c", "user.email=merge-gate@localhost", "commit-tree",
                  item["tree"], "-p", item["base"], "-p", item["head"], "-m", f"merge gate: {item['key']}")
    try:
        _add(repo, work, commit, item["head"])
        return suite(work / "tree", item["base"], work / "home", run, log_path(item["head"]), full=item["pr"] is None)
    finally:
        _stop_cluster(work, work / "home", log_path(item["head"]))
        _clear(repo, work)


def _settle(repo, item: dict, gh, run) -> dict:
    where = f"{item['key']} on {item['base'][:12]}"
    if not item["tree"]:
        item["state"] = FAILURE
        post(item["head"], FAILURE, f"{where}: does not merge onto main", gh)
        return item
    post(item["head"], PENDING, f"{where}: running", gh, started=True)
    began = time.monotonic()
    try:
        failed, scope = tested(repo, item, run)
        item["state"], said = ((FAILURE, f"{failed} failed, log {shown(log_path(item['head']))}") if failed
                               else (SUCCESS, "passed" if scope == FULL else f"passed {guard.CHANGED_NOTE}"))
        _timed(time.monotonic() - began)
    except (GateError, guard.GhError, OSError, subprocess.SubprocessError) as exc:
        item["state"], said = ERROR, f"not tested: {exc}"
        _note(item["head"], f"-> {said}")
    post(item["head"], item["state"], f"{where}: {said}", gh)
    return item


def run_pass(repo, only: int | None = None, again: bool = False, gh=None, run=None, say=print, wait: float = 0.0,
             sleep=time.sleep, clock=time.monotonic, main_only: bool = False, strict: bool = False) -> list[dict]:
    """Test main's tip and each open pull request whose merged tree has no verdict, longest-waiting first, and post one; the rows it judged.

    A pass that finds the lock held leaves a mark, and the holder runs one more pass when it lets go. #2140
    With `only` and `wait`, the call waits that long for the holder, and a tree the holder judged comes back as a row with `cached` set. #2206
    `main_only` tests main's tip alone, and `strict` raises LockHeld when the lock stayed held and nothing came back. #2618
    """
    gh = gh or (lambda argv: guard._gh(argv, cwd=str(repo)))
    with _terminable():
        end = clock() + PASS_BUDGET_S
        held, rows = _pass(repo, only, again, gh, run, say, wait, sleep, clock, main_only, end)
        got = held
        while held and not main_only and clock() < end:
            try:
                _again_path().unlink()
            except FileNotFoundError:
                break
            held, more = _pass(repo, None, False, gh, run, say, 0.0, sleep, clock, False, end)
            rows += more
    if only is not None and wait > 0 and not any((r["pr"] or {}).get("number") == only for r in rows):
        rows += _recorded(repo, only, gh, say)
    if strict and not got and not rows:
        raise LockHeld(f"another merge gate pass holds the lock and did not let go within {int(wait)} s: nothing was tested")
    return rows


def _recorded(repo, number: int, gh, say) -> list[dict]:
    """The verdict an earlier pass left on pull request `number`'s current tree, as a row; [] when it has none."""
    try:
        pr = next((p for p in candidates(gh) if p["number"] == number), None)
        item = plan(repo, pr, gh) if pr else None
    except (GateError, guard.GhError, ValueError, LookupError, TypeError) as exc:
        say(f"not planned, #{number}: {exc}")
        return []
    return [{**item, "cached": True}] if item and item["state"] in FINAL else []


def _lock(fd: int, wait: float, say, sleep, clock) -> bool:
    """Take the lock, waiting up to `wait` seconds for its holder while leaving the mark that makes it run one more pass."""
    from harness import cuts, exclusive
    _again_path().touch()
    if exclusive._take(fd):
        _again_path().unlink(missing_ok=True)
        return True
    if wait <= 0:
        return False
    say(f"another merge gate pass is running: waiting up to {int(wait)} s for it")
    end = clock() + wait
    try:
        with cuts.timeout("merge_gate_wait", "a merge gate call waiting for the pass that holds the lock"):
            while True:
                if exclusive._take(fd):
                    _again_path().unlink(missing_ok=True)
                    return True
                if clock() >= end:
                    raise TimeoutError(f"the lock was held for {int(wait)} s")
                _again_path().touch()
                sleep(LOCK_POLL_S)
    except TimeoutError:
        return False


def _pass(repo, only, again, gh, run, say, wait=0.0, sleep=time.sleep, clock=time.monotonic, main_only=False,
          end: float = math.inf) -> tuple[bool, list[dict]]:
    from harness import cuts, exclusive
    def due(pr):
        try:
            item = plan(repo, pr, gh)
        except (GateError, guard.GhError, ValueError, LookupError, TypeError) as exc:
            say(f"not planned, {'main' if pr is None else '#' + str(pr.get('number'))}: {exc}")
            return None
        if pr is None:
            tip.append(item["head"])
            main.append(item)
        elif item["state"] in FINAL and not again:
            settled.add(pr["number"])
        return item if again or item["state"] not in FINAL else None
    tip: list[str] = []
    main: list[dict] = []
    settled: set[int] = set()
    facts: dict = {}
    fd = os.open(root() / "lock", os.O_RDWR | os.O_CREAT, 0o644)
    held = _lock(fd, wait, say, sleep, clock)
    try:
        if not held:
            say("another merge gate pass is running")
            return False, []
        try:
            collect(repo)
        except (guard.GhError, OSError) as exc:
            say(f"leftovers not collected: {exc}")
        rows, tried, queued, first = [], set(), set(), True
        # the open pull requests are listed again before each tree, so one that merged, closed or moved while another was tested is not
        while True:
            listed = [] if main_only else candidates(gh)
            wanted = [pr for pr in listed if only in (None, pr["number"])]
            if only is not None and not wanted:
                if first:
                    raise GateError(f"#{only} is not an open, non-draft pull request on main from this repository's own branch")
                break
            first = False
            if _moved_on():
                say("a deploy moved the release this pass runs from: leaving the rest to a pass from the new one")
                _again_path().touch()
                return False, rows
            tip.clear()
            main.clear()
            settled.clear()
            todo = [i for i in map(due, ([None] if only is None else []) + wanted) if i and (i["head"], i["key"]) not in tried]
            if only is None and not main_only:
                for head in set(opened()) - {pr["headRefOid"] for pr in wanted} - {i["head"] for i in todo}:
                    _supersede(head, tip[-1] if tip else "", gh, say)
            for i in todo:
                if i["tree"] and (i["head"], i["key"]) not in queued:
                    queued.add((i["head"], i["key"]))
                    post(i["head"], PENDING, f"{i['key']} on {i['base'][:12]}: queued", gh)
            if not main_only:
                _forget_firsts({pr["number"] for pr in listed}, settled)
            if not todo:
                break
            _rank(repo, todo, main[0] if main else None, facts, say)
            item = min(todo, key=_order)
            if clock() >= end:
                tips = [i for i in todo if i["pr"] is None]
                if not tips:
                    cuts.cut("merge_gate_pass_budget", "trees a pass leaves queued for the next", kept=len(rows), dropped=len(todo))
                    say(f"yielding the cpu queue after {int(PASS_BUDGET_S)} s: {len(todo)} queued tree(s) wait for the next pass")
                    return True, rows
                item = tips[0]
            say(f"next: {'main' if item['pr'] is None else '#' + str(item['pr']['number'])} {item['head'][:12]}: {_why(item)}")
            tried.add((item["head"], item["key"]))
            rows.append(_settle(repo, item, gh, run))
        return True, rows
    finally:
        if held:
            exclusive._release(fd)
        os.close(fd)


def _moved_on() -> bool:
    """True when a deploy moved the release link off the release this code runs from."""
    from harness import job_release
    here, now = job_release.here(), job_release.target()
    return here is not None and now is not None and here != now


def _supersede(head: str, tip: str, gh, say) -> None:
    """A pending status whose commit is no longer main's tip or an open pull request's head gets a final one saying so. #2303"""
    text = (f"superseded before it was tested: main's tip is {tip[:12]}" if tip and tip != head
            else "superseded before it was tested: no longer the head of an open pull request")
    try:
        post(head, ERROR, text, gh)
    except guard.GhError as exc:
        say(f"not closed, {head[:12]}: {exc}")


def _first_path() -> Path:
    return root() / "first.json"


def firsts(say=None) -> dict:
    """{pull request number: {"by", "at"}} for each `--first` request a pass has not yet honored; a record that cannot be read is said and replaced by an empty one. #2614"""
    try:
        got = json.loads(_first_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        got = None
    if isinstance(got, dict):
        return got
    if say is not None:
        say("the record of --first requests is unreadable: dropped")
        _save_firsts({})
    return {}


def _save_firsts(rows: dict) -> None:
    from harness import atomic_file
    tmp = _first_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, sort_keys=True), encoding="utf-8")
    atomic_file.replace(tmp, _first_path())


def ask_first(number: int, by: str = "", at: float | None = None) -> dict:
    """Record that `by` asked at `at` for pull request `number` to go first in the next order a pass makes; the running pass reads it before each tree. #2614"""
    import getpass
    row = {"by": by or getpass.getuser(), "at": time.time() if at is None else at}
    _save_firsts({**firsts(), str(number): row})
    return row


def _forget_firsts(open_now: set[int], settled: set[int]) -> None:
    """Drop the `--first` requests of pull requests that closed or have their verdict. #2614"""
    asked = firsts()
    keep = {n: r for n, r in asked.items() if n.isdigit() and int(n) in open_now and int(n) not in settled}
    if keep != asked:
        _save_firsts(keep)


def _stamp(at: float) -> str:
    import datetime
    return datetime.datetime.fromtimestamp(at, datetime.timezone.utc).isoformat(timespec="seconds")


def selected(repo, files: list[str]) -> int | None:
    """How many test files `make test-changed` runs for a change to `files`; None when it runs the whole suite; GateError when the selector cannot say. #2614"""
    out = root() / f"selection-{os.getpid()}.txt"
    out.unlink(missing_ok=True)
    try:
        rc, _ = _run(["uv", "run", "--group", "mcp", "python", "-m", "tests.gauntlet.scope", "--files", *files, "--out", str(out)],
                     Path(repo), dict(os.environ), capture=True)
        if rc:
            raise GateError(f"the test selector exited {rc}")
        return len(out.read_text(encoding="utf-8").split()) if out.exists() else None
    except OSError as exc:
        raise GateError(f"the test selector did not run: {exc}") from exc
    finally:
        out.unlink(missing_ok=True)


_NAMED = re.compile(r"(?:harness|tests|evals|gateway|scripts|tools|voice)/[\w./-]+\.py")


def _named(main: dict, say=None) -> set[str]:
    """The source and test files main's failing gate log names: the failed tests, and the modules their tracebacks pass through; said when the log cannot be read. #2614"""
    try:
        text = log_path(main["head"]).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        if say is not None:
            say(f"main is red but its gate log cannot be read, so no pull request goes first for it: {exc}")
        return set()
    return set(_NAMED.findall(text))


def _facts(repo, i: dict, cache: dict, say) -> dict:
    """The files a pull request changes and how many test files they select, found once per head and base; a selection that cannot be told counts as the whole suite, and is said."""
    key = (i["head"], i["base"])
    if key not in cache:
        try:
            files = _out(repo, "diff", "--name-only", f"{i['base']}...{i['head']}").splitlines()
        except GateError:
            files = []
        try:
            size = selected(repo, files) if files else None
        except GateError as exc:
            say(f"#{i['pr']['number']}: selection not measured, ordered as the whole suite: {exc}")
            size = None
        cache[key] = {"files": files, "size": size}
    return cache[key]


def _rank(repo, items: list[dict], main: dict | None, cache: dict, say=lambda m: None) -> None:
    """Set on each pull request item what `_order` ranks it by: who asked for it first, the file of main's failing log its diff touches, and the test files it selects. #2614"""
    prs = [i for i in items if i["pr"] is not None]
    asked = firsts(say)
    named = _named(main, say) if main is not None and main["state"] == FAILURE else set()
    for i in prs:
        row = asked.get(str(i["pr"]["number"]))
        labelled = FIRST_LABEL in {x.get("name") for x in i["pr"].get("labels") or []}
        i["first"] = ((float(row.get("at") or 0.0), f"asked by {row.get('by', '?')} at {_stamp(float(row.get('at') or 0.0))}") if row
                      else (0.0, f"labelled {FIRST_LABEL}") if labelled else None)
        hit = sorted(named & set(_facts(repo, i, cache, say)["files"])) if named else []
        i["fixes"] = hit[0] if hit else ""
        i["size"] = _facts(repo, i, cache, say)["size"] if len(prs) > 1 else None


def _aged(i: dict, wait: float) -> bool:
    """True for a pull request that has waited the age cap. #2614"""
    capped = i["pr"] is not None and wait >= AGE_CAP_S
    return capped


def _order(i: dict, now: float | None = None) -> tuple:
    """Who asked for a pull request first, then the ones whose diff touches a file main's failing log names, then main's tip once it has waited MAIN_WAIT_S, then pull requests that waited AGE_CAP_S longest-waiting first, then the rest the fewest selected test files first, then main's tip. #2263 #2303 #2614"""
    wait = (time.time() if now is None else now) - i["since"]
    due = i["pr"] is None and wait >= MAIN_WAIT_S
    aged = _aged(i, wait)
    asked = i.get("first")
    size = i.get("size")
    return (asked is None, asked[0] if asked else 0.0, not i.get("fixes"), not due, i["pr"] is None,
            0 if aged else (math.inf if size is None else size), i["since"], (i["pr"] or {}).get("number", 0))


def _why(i: dict, now: float | None = None) -> str:
    """Why `_order` put `i` ahead of the rest, for the pass log. #2614"""
    wait = (time.time() if now is None else now) - i["since"]
    if i.get("first"):
        return i["first"][1]
    if i.get("fixes"):
        return f"its diff touches {i['fixes']}, which main's failing log names"
    if i["pr"] is None:
        return "main's tip"
    if _aged(i, wait):
        return "waited past the age cap"
    return f"selects {i['size']} test files" if i.get("size") is not None else "waited longest"


def _times_path() -> Path:
    return root() / "times.json"


def timings() -> list[float]:
    """Wall seconds of the last trees this machine tested, oldest first."""
    try:
        got = json.loads(_times_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [float(x) for x in got] if isinstance(got, list) else []


def _timed(seconds: float) -> None:
    from harness import atomic_file
    tmp = _times_path().with_suffix(".tmp")
    tmp.write_text(json.dumps([*timings(), round(seconds)][-TIMES_KEPT:]), encoding="utf-8")
    atomic_file.replace(tmp, _times_path())


def eta(ahead: int) -> float:
    """Seconds until a tree with `ahead` trees before it has its verdict, at the median of the last trees."""
    got = sorted(timings())
    each = got[len(got) // 2] if got else GUESS_TREE_S
    return (ahead + 1) * each


def position(repo, number: int, gh) -> dict | None:
    """Where pull request `number` stands: the trees ahead of it and about how long its verdict takes; None when it is not a candidate."""
    prs = candidates(gh)
    mine = next((p for p in prs if p["number"] == number), None)
    if mine is None:
        return None
    items = [plan(repo, p, gh) for p in prs]
    _rank(repo, items, plan(repo, None, gh), {})
    me = next(i for i in items if i["pr"]["number"] == number)
    ahead = sum(1 for i in items if i is not me and i["state"] not in FINAL and _order(i) < _order(me))
    return {"ahead": ahead, "eta_s": eta(ahead), "state": me["state"], "running": _holder()}


def start(repo) -> bool:
    """Start a pass that outlives the call that asked for it, unless one holds the lock; True when one was started."""
    from harness import deploy
    if _holder():
        return False
    with open(root() / "pass.log", "a", encoding="utf-8") as out:
        subprocess.Popen([*deploy.SOH, "merge-gate", "--repo", str(repo)], cwd=str(repo), stdin=subprocess.DEVNULL,
                         stdout=out, stderr=out, start_new_session=True)
    return True


def await_verdict(repo, number: int, wait: float, gh, say, sleep=time.sleep, clock=time.monotonic) -> dict | None:
    """The verdict on pull request `number`'s current tree once a pass has posted it, polling for up to `wait` seconds; None when there is none yet."""
    from harness import cuts
    end = clock() + wait
    try:
        with cuts.timeout("merge_gate_call_wait", "a merge gate call waiting for its verdict"):
            while True:
                got = _recorded(repo, number, gh, say)
                if got:
                    return got[0]
                if clock() >= end:
                    raise TimeoutError(f"no verdict in {int(wait)} s")
                sleep(VERDICT_POLL_S)
    except TimeoutError:
        return None


def _median(values: list[float]) -> float | None:
    return sorted(values)[len(values) // 2] if values else None


def stats(gh, last: int = 30) -> dict:
    """What the last `last` merged pull requests waited: head commit to verdict, a tree's own run, trees per head, verdicts per hour. #2263"""
    from datetime import datetime
    def at(text):
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    prs = json.loads(gh(["pr", "list", "--state", "merged", "--base", "main", "--limit", str(last),
                         "--json", "number,headRefOid,commits"]) or "[]")
    waits, runs, trees, finals = [], [], [], []
    for pr in prs:
        rows = sorted((s for s in json.loads(gh(["api", f"repos/{{owner}}/{{repo}}/commits/{pr['headRefOid']}/statuses?per_page=100"]) or "[]")
                       if s.get("context") == CONTEXT), key=lambda s: s["created_at"])
        done = [s for s in rows if s["state"] in FINAL]
        if not done or not pr.get("commits"):
            continue
        starts = [s for s in rows if (s.get("description") or "").endswith(": running")]
        trees.append(len(starts))
        finals.append(at(done[-1]["created_at"]))
        waits.append((at(done[-1]["created_at"]) - at(pr["commits"][-1]["committedDate"])).total_seconds())
        if starts and at(starts[0]["created_at"]) < at(done[-1]["created_at"]):
            runs.append((at(done[-1]["created_at"]) - at(starts[0]["created_at"])).total_seconds())
    span = (max(finals) - min(finals)).total_seconds() / 3600 if len(finals) > 1 else 0.0
    return {"prs": len(waits), "commit_to_verdict_s": _median(waits), "commit_to_verdict_max_s": max(waits, default=None),
            "tree_run_s": _median(runs), "trees_per_head": _median(trees), "heads_tested_more_than_once": sum(1 for n in trees if n > 1),
            "verdicts_per_hour": round(len(finals) / span, 2) if span else None}


def _refs(src) -> str:
    return _out(src, "ls-remote", "origin", "refs/heads/main", "refs/pull/*/head")


def queue(src=None, conn=None, refs=None) -> dict | None:
    """On the scheduler, queue one pass as a cpu job when origin's main or a pull request head moved since the last one queued, or a pass died with a pending status; else None."""
    src = Path(src) if src is not None else paths.deploy_checkout()
    if src is None or not (src / ".git").exists() or paths.role() != paths.SCHEDULER:
        return None
    mark = hashlib.sha256((refs or _refs)(src).encode()).hexdigest()
    seen = root() / "seen"
    moved = not (seen.exists() and seen.read_text(encoding="utf-8").strip() == mark)
    if not moved and not retestable():
        return None
    job = enqueue(src, conn)
    if job and moved:
        seen.write_text(mark, encoding="utf-8")
    return job


def retestable() -> dict:
    """What `stranded` finds that the poll may still queue a pass for: a tree whose passes have died RETRY_MAX times waits for the owner."""
    from harness import cuts
    rows = stranded()
    kept = {h: v for h, v in rows.items() if not h or v.get("tries", 0) < RETRY_MAX}
    if len(kept) < len(rows):
        cuts.cut("merge_gate_retries", "stranded merge gate verdicts", kept=len(kept), dropped=len(rows) - len(kept))
    return kept


def enqueue(src, conn=None) -> dict | None:
    """One cpu pass for `src` unless one waits or runs already."""
    from harness import deploy, resources
    from harness import workqueue as wq
    with wq._store(conn) as c:
        if wq._select(c, "WHERE requested_by = ? AND state IN (?, ?)", (REQUESTER, wq.PENDING, wq.RUNNING)):
            return None
        return wq.add([*deploy.SOH, "merge-gate", "--repo", str(src)], title="merge gate", cwd=str(src),
                      resource=resources.CPU, requested_by=REQUESTER, conn=c)
