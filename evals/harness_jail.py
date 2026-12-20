"""The jail an external harness runs in: one loopback port out, reads and writes only its own dirs, dies with its owner (#2509, #2519)."""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from evals import repo
from harness import serving

#: Bytes of the child's output kept for a failure's detail.
LOG_TAIL = 4000

#: Where any process may read: the OS and its toolchain, never anything under /Users or the machine's own state.
SYSTEM_READ = ("/usr", "/bin", "/sbin", "/System", "/Library", "/Applications/Xcode.app", "/private/etc",
               "/private/var/db", "/dev")
#: Run by the watcher: kills the harness's process group when the owner's end of the pipe closes without the done byte.
_WATCHER = "import os, signal, sys\nif not os.read(int(sys.argv[2]), 1):\n    os.killpg(int(sys.argv[1]), signal.SIGKILL)\n"
#: Seconds the watcher gets to leave once told the run is over.
WATCHER_EXIT_S = 5

_log = logging.getLogger(__name__)


class JailError(RuntimeError):
    """The harness cannot be confined here, so it is not run."""


def loopback_port(url: str) -> int:
    """The port of a gateway url that is on this machine's loopback; JailError for any other host."""
    parts = urlsplit(url if "//" in url else f"//{url}")
    if (parts.hostname or "") not in serving.LOOPBACK:
        raise JailError(f"the lane gateway {url!r} is not on loopback, the only address a harness may reach")
    return parts.port or (443 if parts.scheme == "https" else 80)


def available() -> bool:
    return sys.platform == "darwin" and Path(repo.SANDBOX_EXEC).is_file()


def runtime_paths(exe) -> list[Path]:
    """The installs a python entry point runs from: its own env, and the interpreter the env points at."""
    return [path.parent.parent for path in (Path(exe), Path(os.path.realpath(exe)))
            if path.parent.name == "bin" and path.parent.parent not in (Path("/"), Path("/Users"), Path.home())]


def profile(port: int, readable=()) -> str:
    """The repo lane's profile (no network, no write outside TASK), plus REPO writable, one loopback port open, reads only where listed."""
    return (repo.PROFILE + '(allow file-write* (subpath (param "REPO")))\n'
            + f'(allow network-outbound (remote ip "localhost:{int(port)}"))\n'
            + '(deny file-read-data)\n(allow file-read-data (literal "/"))\n'
            + "".join(f'(allow file-read-data (subpath "{os.path.realpath(r)}"))\n' for r in (*SYSTEM_READ, *readable)))


def _release(watcher, lifeline) -> None:
    """Tell the watcher the run is over, so it leaves without killing a group that may have been reused."""
    if watcher is None:
        return
    try:
        lifeline.write(b"x")
    except OSError as exc:
        _log.debug("harness watcher already gone: %s", exc)
    try:
        watcher.wait(timeout=WATCHER_EXIT_S)
    except subprocess.TimeoutExpired:
        watcher.kill()
        watcher.wait()


def run(argv: list, *, work: Path, repo_dir: Path, port: int, env: dict, timeout: float,
        readable=()) -> tuple[int, str, bool]:
    """(returncode, output tail, timed out) of argv with repo_dir as cwd, jailed; its process group dies with it and with this process."""
    if not available():
        raise JailError(f"a harness runs under {repo.SANDBOX_EXEC} (macOS); this host has none")
    work.mkdir(parents=True, exist_ok=True)
    sb, log = work / "jail.sb", work / "harness.log"
    sb.write_text(profile(port, [work, repo_dir, *runtime_paths(argv[0]), *readable]), encoding="utf-8")
    cmd = [repo.SANDBOX_EXEC, "-f", str(sb), "-D", f"TASK={os.path.realpath(work)}",
           "-D", f"REPO={os.path.realpath(repo_dir)}", *map(str, argv)]
    timed = False
    tether, held = os.pipe()
    watcher = None
    try:
        with open(log, "wb") as out, os.fdopen(held, "wb", buffering=0) as lifeline:
            proc = subprocess.Popen(cmd, cwd=repo_dir, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, start_new_session=True)
            try:
                watcher = subprocess.Popen([sys.executable, "-I", "-c", _WATCHER, str(proc.pid), str(tether)],
                                           pass_fds=(tether,), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, start_new_session=True)
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed = True
            finally:
                if sys.platform == "win32":
                    proc.kill()
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError) as exc:
                        _log.debug("harness process group already gone: %s", exc)
                proc.wait()
                _release(watcher, lifeline)
    finally:
        os.close(tether)
    return (-9 if timed else proc.returncode), log.read_bytes()[-LOG_TAIL:].decode(errors="replace"), timed
