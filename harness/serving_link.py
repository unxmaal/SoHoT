"""Make the split serving home's deploy a link into the eval home's releases, undo it, and drop the checkout it replaced (#2553, #2322)."""
from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from harness import deploy, deploy_switch, holders, paths, serving_update
from harness.serving_release import Unreadable, layout, read_json, release_of

CHECKOUT = "deploy.checkout"
RECORD = "serving-link.json"
LINKED, CURRENT, REFUSED, UNDONE, DROPPED, FAILED = "linked", "current", "refused", "undone", "dropped", "failed"
#: Written before the swap and before an undo, so a run killed anywhere in between is finished by running the same command again.
LINKING, UNDOING = "linking", "undoing"
TMP = ".deploy.link"
OK = (LINKED, CURRENT, UNDONE, DROPPED, serving_update.NONE)
#: renamex_np's flag that exchanges two paths in one step, so neither is ever missing.
RENAME_SWAP = 2


def swap(a: Path, b: Path) -> None:
    """Exchange two paths in one step: a running unit that resolves `deploy` never finds it missing. macOS; elsewhere there is nothing to exchange with."""
    if sys.platform != "darwin":
        raise OSError("this platform has no atomic exchange of a directory and a link")
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(str(a)), os.fsencode(str(b)), RENAME_SWAP) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(a))


def _freeze(root: Path) -> tuple[str, set] | str:
    """(the interpreter's home, the installed packages without the editable project) of a checkout's venv, else why it cannot be read."""
    try:
        cfg = dict(ln.partition(" = ")[::2] for ln in (root / ".venv" / "pyvenv.cfg").read_text(encoding="utf-8").splitlines() if " = " in ln)
        got = subprocess.run(["uv", "pip", "freeze", "--python", str(root / ".venv" / "bin" / "python")], capture_output=True, text=True,
                             timeout=deploy.PROBE_TIMEOUT_S, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"{root.name}: {exc}"
    return cfg.get("home", ""), {ln for ln in got.stdout.splitlines() if ln and not ln.startswith("-e") and "file://" not in ln}


@dataclass
class Tools:
    """What the conversion calls outside itself; tests plant their own."""
    swap: Callable[[Path, Path], None] = field(default_factory=lambda: swap)
    freeze: Callable[[Path], object] = field(default_factory=lambda: _freeze)


def _record(home: Path) -> dict:
    return read_json(home / RECORD)


def _save(home: Path, rec: dict) -> None:
    deploy_switch.save(home / RECORD, rec)


def _clean(path: Path) -> bool:
    try:
        return deploy._git(path, "status", "--porcelain", "--untracked-files=no") == ""
    except deploy.DeployError:
        return False


def _release_at(eval_home: Path, sha: str) -> Path | None:
    """The built release under the eval home whose commit is `sha`, the live one first."""
    live = release_of(eval_home / "deploy")
    root = eval_home / "releases"
    for rel in (live, *(sorted(root.iterdir()) if root.is_dir() else [])):
        if rel.parent == root and serving_update._built(rel) and (rel / ".venv" / "bin" / "python").exists() and deploy.head_of(rel) == sha:
            return rel
    return None


def _repair(src: Path, moved: Path) -> None:
    """Tell git the worktree it made at the old path now lives at `moved`."""
    deploy._git(src, "worktree", "repair", str(moved))


def _env(eval_home: Path, home: Path) -> dict:
    return deploy_switch.serving_env({"env": serving_update.role_env(eval_home, home), "install_env": str(home / deploy_switch.INSTALL_ENV)}, base=os.environ)


def _refuse(detail: str) -> dict:
    return {"outcome": REFUSED, "detail": detail}


def link(eval_home: Path | str | None = None, *, checks=None, steps=None, tools: Tools | None = None, reinstall: bool = False,
         clock=time.monotonic, sleep=time.sleep, say=print) -> dict:
    """Replace the serving home's checkout with a link to the release at the same commit, keeping the checkout as deploy.checkout.

    The swap is one step, so no process finds `deploy` missing. The release holds the same files and the same packages as the checkout, which is
    read first; where it cannot be shown, the serving units are reinstalled on the link (`reinstall`) so none keeps a path into the other tree."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    checks, steps, tools = checks or serving_update.Checks(), steps or serving_update.Steps(), tools or Tools()
    home, bad = serving_update.home_or_why(eval_home)
    if bad:
        return _refuse(bad)
    if home is None:
        return {"outcome": serving_update.NONE, "detail": f"no serving home beside {eval_home}: nothing to link"}
    old = serving_update._term_handlers()
    try:
        with serving_update.exclusive(eval_home):
            return _link(eval_home, home, checks, steps, tools, reinstall, clock, sleep, say)
    except (serving_update.Busy, Unreadable) as exc:
        return _refuse(str(exc))
    finally:
        for sig, handler in old:
            signal.signal(sig, handler)


def _link(eval_home: Path, home: Path, checks, steps, tools: Tools, reinstall: bool, clock, sleep, say) -> dict:
    kind, deploy_dir, keep, tmp = layout(home), home / "deploy", home / CHECKOUT, home / TMP
    rec = _record(home)
    if kind == "link":
        if rec.get("state") == LINKING:
            return _finish(eval_home, home, rec, steps, tools, reinstall)
        if rec.get("state") == UNDOING:
            return _refuse("an undo was interrupted: run `soh serving link --undo` to finish it")
        return {"outcome": CURRENT, "detail": f"{deploy_dir} is already a link to {release_of(deploy_dir).name}"}
    if kind != "checkout":
        return _refuse(f"{deploy_dir} is neither a link nor a checkout")
    if rec.get("state") == UNDOING:
        return _refuse("an undo was interrupted: run `soh serving link --undo` to finish it before another conversion")
    if keep.exists() or keep.is_symlink() or (tmp.is_dir() and not tmp.is_symlink()):
        return _refuse(f"{keep} (or {tmp}) already exists: a conversion was undone or left over; look at it before another")
    sha = deploy.head_of(deploy_dir)
    why = [r for r in (checks.deploying(), checks.gate(eval_home), checks.env_problem(home / "install.env")) if r]
    if checks.loops(home):
        why.append("a loop runs under the serving home; launchd.sh would refuse")
    if not sha:
        why.append(f"cannot read the commit {deploy_dir} is on")
    elif not _clean(deploy_dir):
        why.append(f"{deploy_dir} has local edits (git status); it only ever runs a commit")
    rel = _release_at(eval_home, sha) if sha else None
    if sha and rel is None:
        why.append(f"no built release under {eval_home / 'releases'} is at {sha[:12]}: deploy that commit first (soh deploy now {sha})")
    if why:
        return _refuse("; ".join(why))
    if rel is not None and not reinstall:
        mine, theirs = tools.freeze(deploy_dir), tools.freeze(rel)
        if isinstance(mine, str) or isinstance(theirs, str):
            return _refuse(f"cannot compare the two virtual environments ({mine if isinstance(mine, str) else theirs}); `--reinstall` moves the units onto the link instead")
        if mine != theirs:
            return _refuse(f"the checkout's virtual environment and {rel.name}'s differ, so a running unit's lazy imports could mix them; "
                           f"`--reinstall` restarts the serving units on the link instead")
    if reinstall:
        busy = serving_update.idle(checks, clock, sleep, "the serving link")
        if busy:
            return _refuse(busy)
    tmp.unlink(missing_ok=True)
    os.symlink(rel, tmp)
    _save(home, {"state": LINKING, "at": time.time(), "release": str(rel), "sha": sha, "checkout": str(keep), "reinstall": reinstall})
    try:
        tools.swap(deploy_dir, tmp)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        _save(home, {"state": FAILED, "at": time.time()})
        return _refuse(f"the swap failed and nothing moved: {exc}")
    try:
        os.rename(tmp, keep)
    except OSError as exc:
        try:
            tools.swap(deploy_dir, tmp)
            tmp.unlink()
            _save(home, {"state": FAILED, "at": time.time()})
        except OSError as back:
            return {"outcome": FAILED, "detail": f"the swap landed ({deploy_dir} is the link to {rel.name}) but moving the old checkout to {keep} failed ({exc}) and swapping back "
                                                f"failed too ({back}); the old checkout is at {tmp}; run `soh serving link` again to finish it"}
        return _refuse(f"the old checkout could not be moved to {keep} ({exc}); the swap was undone and nothing moved")
    return _finish(eval_home, home, _record(home), steps, tools, reinstall)


def _finish(eval_home: Path, home: Path, rec: dict, steps, tools: Tools, reinstall: bool) -> dict:
    """After the swap: the old checkout in its place beside the link, git told, checked, and only then recorded as linked; undone if the check fails.

    A link that has moved on to another release since (a deploy ran between a kill and this re-run) is left where it is: the old checkout is never put back over it."""
    deploy_dir, keep, tmp = home / "deploy", home / CHECKOUT, home / TMP
    rel, sha = Path(rec["release"]), str(rec.get("sha") or "")
    reinstall = reinstall or bool(rec.get("reinstall"))
    try:
        if tmp.is_dir() and not tmp.is_symlink() and not keep.exists():
            os.rename(tmp, keep)
        if not keep.is_dir():
            return {"outcome": FAILED, "detail": f"the old checkout is at neither {keep} nor {tmp}"}
        _repair(rel, keep)
        if release_of(deploy_dir) != rel.resolve():
            _save(home, {**rec, "state": LINKED, "at": time.time()})
            return {"outcome": LINKED, "detail": f"{deploy_dir} has moved on to {release_of(deploy_dir).name} since the swap; it was left there, and the old checkout is kept as {keep}"}
        bad = _verify(eval_home, home, rel, steps, reinstall)
        if not bad:
            _save(home, {**rec, "state": LINKED, "at": time.time()})
    except Exception as exc:  # noqa: BLE001 - whatever stopped it after the swap is undone below
        bad = f"{type(exc).__name__}: {exc}"
    if bad:
        undone = _undo(eval_home, home, tools, steps, restart=reinstall)
        return {"outcome": FAILED, "detail": f"{bad}; undone: {undone}"}
    return {"outcome": LINKED, "detail": f"{deploy_dir} now links to {rel.name} ({sha[:12]}); the checkout is kept as {keep}"}


def _verify(eval_home: Path, home: Path, rel: Path, steps, reinstall: bool) -> str:
    """'' when the link names the release, holds its commit, and the serving units audit and its lanes read as before."""
    link_ = home / "deploy"
    if not link_.is_symlink() or release_of(link_) != rel.resolve():
        return f"{link_} does not name {rel}"
    environ = _env(eval_home, home)
    with open(home / "logs" / "serving-link.log" if (home / "logs").is_dir() else os.devnull, "a", encoding="utf-8") as log:
        for argv in ([steps.install] if reinstall else []) + [steps.audit, steps.lanes]:
            rc, why = deploy_switch.run(argv, str(rel), deploy_switch.VERIFY_TIMEOUT_S, log, environ=environ)
            if rc != 0:
                return f"{' '.join(map(str, argv[-2:]))} {why or f'exited rc {rc}'}"
    return ""


def _undo(eval_home: Path, home: Path, tools: Tools, steps, restart: bool = False) -> str:
    """The link and its kept checkout exchanged back; what it did. Each step looks at what is there, and the record stays `undoing` until the reinstall is done, so a run killed anywhere is finished by the next."""
    deploy_dir, keep = home / "deploy", home / CHECKOUT
    prior = _record(home)
    restart = restart or (prior.get("state") == UNDOING and bool(prior.get("restart")))
    _save(home, {**prior, "state": UNDOING, "at": time.time(), "restart": restart})
    if deploy_dir.is_symlink() and keep.is_dir() and not keep.is_symlink():
        tools.swap(deploy_dir, keep)
    if keep.is_symlink():
        keep.unlink()
    _repair(deploy_dir, deploy_dir)
    said = f"{deploy_dir} is the checkout again"
    if restart:
        with open(os.devnull, "a", encoding="utf-8") as log:
            rc, why = deploy_switch.run(steps.install, str(deploy_dir), deploy_switch.INSTALL_TIMEOUT_S, log, environ=_env(eval_home, home))
        said += "; the serving units were reinstalled on it" if rc == 0 else f"; reinstalling them on it failed ({why or rc})"
    _save(home, {"state": UNDONE, "at": time.time()})
    return said


def undo(eval_home: Path | str | None = None, *, tools: Tools | None = None, steps=None, checks=None) -> dict:
    """Put the kept checkout back, while the link still names the commit it is on; nothing else changes."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    tools, steps, checks = tools or Tools(), steps or serving_update.Steps(), checks or serving_update.Checks()
    home, bad = serving_update.home_or_why(eval_home)
    if bad:
        return _refuse(bad)
    if home is None:
        return {"outcome": serving_update.NONE, "detail": "no serving home: nothing to undo"}
    old = serving_update._term_handlers()
    try:
        with serving_update.exclusive(eval_home):
            deploy_dir, keep, rec = home / "deploy", home / CHECKOUT, _record(home)
            if rec.get("state") == UNDOING:
                return {"outcome": UNDONE, "detail": _undo(eval_home, home, tools, steps)}
            if rec.get("state") == LINKING:
                return _refuse("a conversion was interrupted: run `soh serving link` to finish it, then undo")
            if layout(home) != "link" or not (keep / ".git").exists():
                return _refuse(f"{deploy_dir} is not a link with a kept {keep}: nothing to undo")
            busy = checks.deploying()
            if busy:
                return _refuse(busy)
            ran, kept = deploy.head_of(deploy_dir), deploy.head_of(keep)
            if ran != kept:
                return _refuse(f"the link has moved to {ran[:12]} since; the kept checkout is at {kept[:12]}, and putting it back would roll the serving "
                               f"home's code back without its checks")
            return {"outcome": UNDONE, "detail": _undo(eval_home, home, tools, steps)}
    except (serving_update.Busy, Unreadable) as exc:
        return _refuse(str(exc))
    except OSError as exc:
        return {"outcome": FAILED, "detail": str(exc)}
    finally:
        for sig, handler in old:
            signal.signal(sig, handler)


def drop_checkout(eval_home: Path | str | None = None, *, checks=None) -> dict:
    """Delete the kept checkout, once a move has verified on the link, it is clean and no process runs from it."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    checks = checks or serving_update.Checks()
    home, bad = serving_update.home_or_why(eval_home)
    if bad:
        return _refuse(bad)
    if home is None:
        return {"outcome": serving_update.NONE, "detail": "no serving home: nothing to drop"}
    old = serving_update._term_handlers()
    try:
        with serving_update.exclusive(eval_home):
            keep, rec = home / CHECKOUT, _record(home)
            if layout(home) != "link" or not (keep / ".git").exists() or rec.get("state") != LINKED:
                return _refuse(f"there is no kept checkout {keep} beside a finished link (the conversion record says {rec.get('state') or 'nothing'})")
            why = [checks.deploying()] if checks.deploying() else []
            moved = serving_update.record(home)
            if not (moved.get("outcome") == "updated" and float(moved.get("started") or 0) > float(rec.get("at") or 0)):
                why.append("no move of the serving home has verified on the link since it was made (soh deploy serving-update, or a deploy with --with-serving)")
            if not _clean(keep):
                why.append(f"{keep} has local edits")
            held = holders.holding([keep])
            if held is None:
                why.append(f"cannot tell whether a process runs from {keep}")
            elif held.get(keep):
                why.append(f"a process runs from {keep}: {'; '.join(held[keep][:3])}")
            if why:
                return _refuse("; ".join(why))
            deploy._git(release_of(home / "deploy"), "worktree", "remove", str(keep))
            _save(home, {**rec, "state": DROPPED, "dropped_at": time.time()})
            return {"outcome": DROPPED, "detail": f"{keep} is removed"}
    except (serving_update.Busy, Unreadable) as exc:
        return _refuse(str(exc))
    except (OSError, deploy.DeployError) as exc:
        return {"outcome": FAILED, "detail": str(exc)}
    finally:
        for sig, handler in old:
            signal.signal(sig, handler)
