"""Restart a runaway fseventsd from a root LaunchDaemon: save evidence, TERM then KILL, one JSON line per action (#2479)."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    from harness import fseventsd
except ImportError:  # the root-owned copy sits beside its own fseventsd.py, with no harness package
    import fseventsd

MIB = 1024 ** 2
#: Resident bytes of fseventsd from which this pass restarts it; the same default as the RUNAWAY grade. #2479.
THRESHOLD_BYTES = 4096 * MIB
#: Evidence sets kept; the oldest beyond it are removed after each save. #2479.
KEEP_SETS = 10
#: Whether to restart when the evidence could not be saved; off, the action is refused and recorded. #2479.
RESTART_WITHOUT_EVIDENCE = False
#: Seconds the same pid may outlive TERM before KILL. #2479.
TERM_WAIT_S = 10.0
#: Seconds the same pid may outlive KILL before the restart is a failure. #2479.
KILL_WAIT_S = 10.0
#: Seconds for a new pid to appear after the old one is gone. #2479.
NEW_PID_WAIT_S = 30.0
#: Seconds between two looks at the process list while waiting. #2479.
POLL_S = 0.5
#: Seconds the sample command observes the daemon for. #2479.
SAMPLE_S = 5
#: Seconds one evidence command or one ps may take. #2479.
CMD_TIMEOUT_S = 60.0
#: Action lines kept in the log; older ones are dropped when twice this many have accumulated. #2479.
LOG_KEEP_LINES = 2000

LOG_NAME = fseventsd.RESTARTS_NAME
EVIDENCE_DIR = "fseventsd-evidence"
FSEVENTS_DIR = "/System/Volumes/Data/.fseventsd"
BIN = {"ps": "/bin/ps", "kill": "/bin/kill", "ls": "/bin/ls", "sample": "/usr/bin/sample", "top": "/usr/bin/top"}
PS_ARGS = ["-axo", "pid=,rss=,comm="]
SET = re.compile(r"^\d{8}T\d{6}Z-pid\d+$")
RC_OK, RC_PS, RC_NO_EVIDENCE, RC_SURVIVED, RC_NO_NEW_PID, RC_LOG = 0, 1, 2, 3, 4, 5


class Host:
    """The machine's side of a pass: commands, the clock, the owner's files. A test replaces it."""

    def __init__(self, bin_dir: str | None = None, owner: str | None = None):
        self.bin_dir, self.owner = bin_dir, owner

    def run(self, name: str, args: list[str], timeout: float) -> tuple[int, str]:
        exe = str(Path(self.bin_dir) / name) if self.bin_dir else BIN[name]
        try:
            p = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            part = exc.stdout or ""
            return 124, part.decode(errors="replace") if isinstance(part, bytes) else part
        except OSError as exc:
            return 127, str(exc)
        return p.returncode, p.stdout + (p.stderr if p.returncode else "")

    def sleep(self, s: float) -> None:
        time.sleep(s)

    def now(self) -> float:
        return time.time()

    def own(self, path: Path) -> None:
        """Hand `path` to the owner's user so the harness, which does not run as root, can read and trim it."""
        if not self.owner or sys.platform == "win32":
            return
        import pwd
        pw = pwd.getpwnam(self.owner)
        os.chown(path, pw.pw_uid, pw.pw_gid, follow_symlinks=False)


def reading(host: Host) -> tuple[dict | None, str]:
    """(fseventsd's {pid, rss_bytes} or None when none runs, the error text); an error means ps itself failed."""
    rc, out = host.run("ps", PS_ARGS, CMD_TIMEOUT_S)
    if rc != 0:
        return None, f"ps rc {rc}: {out.strip()[:200]}"
    got = fseventsd.parse_ps(out)
    return (None if got is None else {"pid": got[0], "rss_bytes": got[1]}), ""


def save_evidence(host: Host, root: Path, pid: int, at: float, keep: int = KEEP_SETS, fsevents: str = FSEVENTS_DIR) -> tuple[str | None, list[str]]:
    """Write ls, sample and top of the daemon into a dated set under `root`; (the set's directory or None, what failed)."""
    name = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(at))}-pid{pid}"
    out = root / EVIDENCE_DIR / name
    errors = []
    if (root / EVIDENCE_DIR).is_symlink() or out.is_symlink():
        return None, [f"{out} is behind a symlink, which a root pass will not write through"]
    try:
        out.mkdir(parents=True, exist_ok=True)
        host.own(root / EVIDENCE_DIR)
        host.own(out)
    except OSError as exc:
        return None, [f"directory {out}: {exc}"]
    for file, cmd, args, limit in (("ls.txt", "ls", ["-laT", fsevents], CMD_TIMEOUT_S),
                                   ("sample.txt", "sample", [str(pid), str(SAMPLE_S)], SAMPLE_S + CMD_TIMEOUT_S),
                                   ("top.txt", "top", ["-l", "1", "-stats", "pid,mem,cmprs", "-pid", str(pid)], CMD_TIMEOUT_S)):
        rc, text = host.run(cmd, args, limit)
        try:
            (out / file).write_text(text, encoding="utf-8")
            (out / file).chmod(0o644)
            host.own(out / file)
        except OSError as exc:
            errors.append(f"{file}: {exc}")
            continue
        if rc != 0 or not text.strip():
            errors.append(f"{cmd} rc {rc}" + ("" if text.strip() else ", no output"))
    prune(root / EVIDENCE_DIR, keep)
    return str(out), errors


def prune(folder: Path, keep: int) -> None:
    """Remove all but the newest `keep` evidence sets; a name that is not a set is left alone."""
    sets = sorted(p for p in folder.iterdir() if p.is_dir() and SET.match(p.name))
    for old in sets[:max(len(sets) - keep, 0)]:
        shutil.rmtree(old, ignore_errors=True)


def wait_change(host: Host, old_pid: int, seconds: float) -> tuple[str, dict | None]:
    """Look until a pid other than `old_pid` runs ("new"), or `seconds` pass with the same pid ("same") or none ("gone")."""
    end, state, got = host.now() + seconds, "gone", None
    while True:
        got, err = reading(host)
        if err:
            return "error", None
        if got is not None and got["pid"] != old_pid:
            return "new", got
        state = "gone" if got is None else "same"
        if host.now() >= end:
            return state, got
        host.sleep(POLL_S)


def restart(host: Host, old_pid: int) -> dict:
    """TERM, then KILL if the pid outlives TERM_WAIT_S, then wait for a new pid: {outcome, reason, rc, signal, new}."""
    sig = "TERM"
    host.run("kill", ["-TERM", str(old_pid)], CMD_TIMEOUT_S)
    state, new = wait_change(host, old_pid, TERM_WAIT_S)
    if state == "same":
        sig = "KILL"
        host.run("kill", ["-KILL", str(old_pid)], CMD_TIMEOUT_S)
        state, new = wait_change(host, old_pid, KILL_WAIT_S)
        if state == "same":
            return {"outcome": fseventsd.FAILED, "reason": f"pid {old_pid} is still alive {KILL_WAIT_S:g} s after KILL", "rc": RC_SURVIVED, "signal": sig, "new": None}
    if state == "gone":
        state, new = wait_change(host, old_pid, NEW_PID_WAIT_S)
    if state != "new":
        why = "ps failed while waiting for the new fseventsd" if state == "error" else f"no new fseventsd appeared within {NEW_PID_WAIT_S:g} s of the restart"
        return {"outcome": fseventsd.FAILED, "reason": why, "rc": RC_NO_NEW_PID, "signal": sig, "new": None}
    return {"outcome": fseventsd.RESTARTED, "reason": "", "rc": RC_OK, "signal": sig, "new": new}


def log_action(host: Host, root: Path, entry: dict) -> None:
    """Append `entry` as one JSON line to the log the harness reads, owned by the owner's user."""
    file = root / LOG_NAME
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")
    lines = file.read_text(encoding="utf-8").splitlines()
    if len(lines) > 2 * LOG_KEEP_LINES:
        tmp = file.with_name(f".{LOG_NAME}.tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644), "w", encoding="utf-8") as fh:
            fh.write("".join(ln + "\n" for ln in lines[-LOG_KEEP_LINES:]))
        os.replace(tmp, file)
    file.chmod(0o644)
    host.own(file)


def once(host: Host, root: Path, threshold: int = THRESHOLD_BYTES, keep: int = KEEP_SETS, without_evidence: bool = RESTART_WITHOUT_EVIDENCE,
         fsevents: str = FSEVENTS_DIR) -> tuple[int, dict | None]:
    """One pass: (rc, the action line written or None). Below the threshold, with no daemon, it does nothing and writes nothing."""
    old, err = reading(host)
    if err:
        print(f"fseventsd-restart: {err}", file=sys.stderr)
        return RC_PS, None
    if old is None or old["rss_bytes"] < threshold:
        return RC_OK, None
    at = host.now()
    ev_dir, ev_errors = save_evidence(host, root, old["pid"], at, keep, fsevents)
    entry = {"at": at, "old_pid": old["pid"], "old_bytes": old["rss_bytes"], "evidence_dir": ev_dir, "evidence_ok": not ev_errors,
             "evidence_errors": ev_errors, "new_pid": None, "new_bytes": None, "signal": None}
    if ev_errors and not without_evidence:
        entry.update(outcome=fseventsd.REFUSED, rc=RC_NO_EVIDENCE, reason="evidence not saved, so fseventsd was left running: " + "; ".join(ev_errors))
    else:
        done = restart(host, old["pid"])
        new = done.pop("new")
        entry.update(done, new_pid=new and new["pid"], new_bytes=new and new["rss_bytes"])
    try:
        log_action(host, root, entry)
    except OSError as exc:
        print(f"fseventsd-restart: the action was {entry['outcome']} but the log cannot be written ({exc}): {json.dumps(entry, sort_keys=True)}", file=sys.stderr)
        return RC_LOG, entry
    print(f"fseventsd-restart: {entry['outcome']} pid {entry['old_pid']} at {entry['old_bytes']} bytes, rc {entry['rc']}"
          + (f", new pid {entry['new_pid']}" if entry["new_pid"] else "") + (f": {entry['reason']}" if entry["reason"] else ""))
    return entry["rc"], entry


def main(argv: list[str] | None = None, host: Host | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fseventsd_restart", description="restart a runaway fseventsd, saving evidence first")
    ap.add_argument("--dir", required=True, help="the serving directory: the action log and the evidence sets go under it")
    ap.add_argument("--owner", help="the user the log and the evidence belong to")
    ap.add_argument("--threshold-bytes", type=int, default=THRESHOLD_BYTES)
    ap.add_argument("--keep", type=int, default=KEEP_SETS)
    ap.add_argument("--restart-without-evidence", action="store_true", default=RESTART_WITHOUT_EVIDENCE)
    ap.add_argument("--bin-dir", help="look the commands up here instead of their system paths")
    a = ap.parse_args(argv)
    host = host or Host(a.bin_dir, a.owner)
    return once(host, Path(a.dir), a.threshold_bytes, a.keep, a.restart_without_evidence)[0]


if __name__ == "__main__":
    sys.exit(main())
