"""The jail an external harness runs in: one loopback port out, writes only to its own dirs (#2509)."""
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


def profile(port: int, denied=(), readable=()) -> str:
    """The repo lane's profile (no network, no write outside TASK), plus REPO writable and one loopback port open."""
    return (repo.PROFILE + '(allow file-write* (subpath (param "REPO")))\n'
            + f'(allow network-outbound (remote ip "localhost:{int(port)}"))\n'
            + "".join(f'(deny file-read-data (subpath "{os.path.realpath(d)}"))\n' for d in denied)
            + "".join(f'(allow file-read-data (subpath "{os.path.realpath(r)}"))\n' for r in readable))


def run(argv: list, *, work: Path, repo_dir: Path, port: int, env: dict, timeout: float,
        denied=(), readable=()) -> tuple[int, str, bool]:
    """(returncode, output tail, timed out) of argv with repo_dir as cwd, jailed; its process group dies with it."""
    if not available():
        raise JailError(f"a harness runs under {repo.SANDBOX_EXEC} (macOS); this host has none")
    work.mkdir(parents=True, exist_ok=True)
    sb, log = work / "jail.sb", work / "harness.log"
    sb.write_text(profile(port, denied, [work, repo_dir, *readable]), encoding="utf-8")
    cmd = [repo.SANDBOX_EXEC, "-f", str(sb), "-D", f"TASK={os.path.realpath(work)}",
           "-D", f"REPO={os.path.realpath(repo_dir)}", *map(str, argv)]
    timed = False
    with open(log, "wb") as out:
        proc = subprocess.Popen(cmd, cwd=repo_dir, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
        try:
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
    return (-9 if timed else proc.returncode), log.read_bytes()[-LOG_TAIL:].decode(errors="replace"), timed
