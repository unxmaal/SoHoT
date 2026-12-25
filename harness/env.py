"""Where the weights live, resolved by the CLI rather than by the shell.

`scripts/env.sh` has always done this for the services, but it is SOURCED: it
only helps a shell that ran it. Once `lh` is installed on PATH it runs from any
directory with nothing sourced, and `lh image` spawns mflux, which reads
HF_HOME. Unset, huggingface_hub silently falls back to ~/.cache/huggingface and
starts re-downloading weights that are already on the volume -- gigabytes, with
no error, onto the disk this machine has least of.

THERE IS NO CANDIDATE LIST ANY MORE. This used to hunt through
two named external volumes and ~/.cache/huggingface, which is one person's
Mac written into the repo: the Windows port had to fork the list
in Python, env.sh had to fork it again in shell, and a test existed whose only
job was to notice when the two forks drifted. The default is now a path inside
the working tree, and a machine that wants a fast drive says so with HF_ROOT.

WHAT IS SAID IS STILL CHECKED. An explicit HF_ROOT goes through the same
writability and free-space tests as the default; it does NOT bypass them. That
was a real bug once -- an unwritable and a nonexistent path both passed with
exit 0 -- and "the caller says where" must not become "and stop looking".
The rule is FREE SPACE, not "is this external": that refuses this machine's
internal disk, which sits at 91%, for the reason that actually matters, and it
will not refuse the Studio's.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path

from harness import disk_capacity

READ_PROBE_S = 15.0

#: Enough to pull a normal model without filling the disk. NOT enough for
#: MiniMax-H3's 134 GiB checkpoint, and deliberately so: this used to be 160
#: for that one model, which made every location on every ordinary machine
#: unusable -- including the in-tree default and every CI runner -- to guard a
#: download that already guards itself. scripts/fetch-h3-weights.sh demands its
#: own 160 GB and setup-omnisvg.sh its own 40, at the point where the size is
#: actually known. A global floor cannot know what is about to be fetched.
HF_MIN_FREE_GB = 20


def min_free_gb(environ=None) -> int:
    """The floor env.sh reads: HF_MIN_FREE_GB from the environment, else the constant. #2011."""
    environ = os.environ if environ is None else environ
    try:
        return int(environ.get("HF_MIN_FREE_GB") or HF_MIN_FREE_GB)
    except ValueError:
        return HF_MIN_FREE_GB


_floor = min_free_gb

#: Where weights land when nobody says otherwise. Inside the checkout, so it
#: exists on every machine, needs no drive letter and no mount, and is the same
#: answer on every machine, needing no drive letter and no mount. Gitignored.
#: env.sh computes the same path; test_harness_env.py fails if they disagree.
DEFAULT_ROOT = "hf_root"

#: This machine's real weights volume, set in the environment rather than
#: shipped in the source. See README for the HF_ROOT examples.
ROOT_VAR = "HF_ROOT"


def default_root() -> str:
    """The in-tree default, absolute. Relative would scatter caches into
    whatever directory `lh` happened to be run from, which is the bug
    harness/paths.py exists to remember."""
    return str(Path(__file__).resolve().parent.parent / DEFAULT_ROOT)


def configured() -> str:
    """HF_ROOT, then an HF_HOME already set, then the default: env.sh's order.
    Reading HF_ROOT alone put H3's weights inside the checkout. #345."""
    return (os.environ.get(ROOT_VAR) or os.environ.get("HF_HOME")
            or default_root())


def weights_home(environ=None) -> Path:
    """HF_HOME, else HF_ROOT, else the HF_HOME this machine's install recorded, else huggingface_hub's own default. #1797."""
    environ = os.environ if environ is None else environ
    got = environ.get("HF_HOME") or environ.get(ROOT_VAR)
    if not got:
        from harness import install_env, paths
        got = install_env.read(install_env.path(paths.machine_home())).get("HF_HOME", "")
    return Path(got) if got else Path.home() / ".cache" / "huggingface"


def beside() -> Path:
    """Where the things too big for the hub cache go: corpora, and the 134 GiB
    of H3 weights. Beside the weights root, so pointing HF_ROOT at a drive
    moves them together and the default stays inside the checkout."""
    return Path(configured()).resolve().parent


def corpora() -> Path:
    """LH_CORPORA, else beside the weights root: scripts/audition.sh reads the same."""
    return Path(os.environ.get("LH_CORPORA") or beside() / "corpora")


def _anchor(path: str) -> Path | None:
    """The nearest ancestor that exists, since the target may not yet."""
    p = Path(path)
    while not p.exists():
        parent = p.parent
        if parent == p:
            return None
        p = parent
    return p


def free_gb(path: str) -> int:
    anchor = _anchor(path)
    if anchor is None:
        return 0
    try:
        return disk_capacity.free_bytes(anchor) // (1024 ** 3)
    except OSError:
        return 0


def _writable(anchor: Path) -> bool:
    """Whether a directory can actually be written to.

    `os.access(W_OK)` reflects only the read-only ATTRIBUTE on Windows: it
    answered True for the drive root, which a standard user cannot write to,
    while an actual write raised PermissionError. That matters here because an
    unmounted candidate walks up to the root -- `/Volumes/FAST/hf` with
    nothing mounted anchors at `/`, and on macOS the check holds only because
    `/` genuinely is not user-writable. Windows had no such backstop, so every
    bogus candidate resolved to the drive root and was accepted.

    The probe is created and removed. That is not the "litter empty
    directories" this module refuses to do: nothing survives the call.
    """
    if os.name != "nt":
        return os.access(anchor, os.W_OK)
    probe = anchor / f".localharness-write-probe-{os.getpid()}"
    try:
        probe.touch()
    except OSError:
        return False
    try:
        probe.unlink()
    except OSError:
        pass
    return True


NOT_MOUNTED = "is not mounted"


def unmounted(path: str) -> str:
    """The volume `path` lives on when its parent is missing (the topmost missing directory above it), else ''; env.sh's _hf_unmounted. #1481."""
    p = Path(path).parent
    if p.is_dir():
        return ""
    while p.parent != p and not p.parent.exists():
        p = p.parent
    return str(p)


#: refusal() kinds: what a cause is, without the numbers that change every minute. #2011.
UNMOUNTED, UNREADABLE, UNWRITABLE, LOW_SPACE = "not mounted", "unreadable", "not writable", "low space"


def problem(path: str, min_free_gb: int, record: bool = True) -> str:
    """Why weights may not be written here, in env.sh's words, '' when they may; a missing parent is a volume not mounted."""
    return refusal(path, min_free_gb, record)[1]


def refusal(path: str, min_free_gb: int, record: bool = True) -> tuple[str, str]:
    """(kind, problem()'s words), ('', '') when weights may be written here; a volume that does not answer in READ_PROBE_S is unreadable. #2011, #2487."""
    import threading
    got: list = []

    def work():
        try:
            got.append((True, _refusal(path, min_free_gb, record)))
        except BaseException as exc:  # noqa: BLE001 - re-raised below, in the caller's thread
            got.append((False, exc))

    t = threading.Thread(target=work, daemon=True, name="env-refusal")
    t.start()
    t.join(READ_PROBE_S)
    if got:
        ok, val = got[0]
        if ok:
            return val
        raise val
    if record:
        from harness import cuts
        cuts.cut("read_probe", "weights location refused: the volume did not answer", value=READ_PROBE_S, kept=0, dropped=1)
    return UNREADABLE, f"{path} did not answer within {READ_PROBE_S:g}s"


def _refusal(path: str, min_free_gb: int, record: bool) -> tuple[str, str]:
    vol = unmounted(path)
    if vol:
        return UNMOUNTED, f"{vol} {NOT_MOUNTED}"
    anchor = _anchor(path)
    if anchor is None:
        return UNREADABLE, f"{path} cannot be read"
    if not _writable(anchor):
        return UNWRITABLE, f"{path} is not writable"
    free = free_gb(path)
    if free < min_free_gb:
        if record:
            from harness import cuts
            cuts.cut("harness/env.py:HF_MIN_FREE_GB", "weights location refused: too little free space",
                     value=min_free_gb, kept=0, dropped=1)
        return LOW_SPACE, f"{path} has {free}GB free, under the {min_free_gb}GB it needs"
    # READABILITY, which none of the above implies. Under macOS TCC a volume
    # stats fine, reports free space and appears in /Volumes while listing it
    # raises -- and mlx_lm then hangs forever inside os.listdir with no log and
    # 0% CPU. Listing one entry is the cheapest way to find out here instead.
    try:
        next(os.scandir(anchor), None)
    except OSError:
        return UNREADABLE, f"{path} cannot be read"
    return "", ""


def usable(path: str, min_free_gb: int | None = None) -> bool:
    """Whether weights may be written here: problem() has nothing to say."""
    return not problem(path, _floor() if min_free_gb is None else min_free_gb)


def resolve(root: str | None = None,
            min_free_gb: int | None = None) -> str | None:
    """The weights location, or None if it is not usable.

    One location, checked. Not a search: a search is how the wrong disk gets
    chosen quietly, and how "which of three mounts answered today" became a
    property of the run.
    """
    root = configured() if root is None else root
    return root if usable(root, min_free_gb) else None


def guard(stream=None, environ=None, root: str | None = None,
          min_free_gb: int | None = None) -> str | None:
    """apply() plus the warning, for every entry point that spawns a generator.

    ONE IMPLEMENTATION BECAUSE THERE ARE SEVERAL CALLERS. `lh` had this inline
    and `python -m evals.run` had nothing, so the command the screen tier
    prints for a user to copy was the one without the guard, and 53 GiB of
    duplicate weights landed on the smallest disk. Issue #191. A second copy
    of the warning text would be the same duplication RULE #237 is about.
    """
    import sys as _sys

    environ = os.environ if environ is None else environ
    min_free_gb = _floor(environ) if min_free_gb is None else min_free_gb
    got = apply(environ=environ, root=root, min_free_gb=min_free_gb)
    if got is None:
        tried = environ.get("HF_HOME") or (root if root is not None else environ.get(ROOT_VAR)) or configured()
        print(f"warning: no usable weights location: {problem(tried, min_free_gb, record=False) or tried}; "
              "set HF_ROOT or HF_HOME", file=stream if stream is not None else _sys.stderr)
    return got


def apply(environ=None, root: str | None = None,
          min_free_gb: int | None = None) -> str | None:
    """Put HF_HOME in `environ` if it is not already there. Returns what it is.

    Returns None rather than guessing when nothing is usable: a wrong HF_HOME
    is worse than none, because huggingface_hub will happily fill it.
    """
    environ = os.environ if environ is None else environ
    min_free_gb = _floor(environ) if min_free_gb is None else min_free_gb
    # Cached weights should not depend on the network. mlx_lm.server issues a
    # HEAD to huggingface.co on every model switch even for local files, so a
    # wifi blip turns into a model "failure" mid-run.
    environ.setdefault("HF_HUB_OFFLINE", "1")

    # #140 made this agree with env.sh on PRECEDENCE and left VALIDATION
    # split: the shell routed an inherited HF_HOME through _hf_usable while
    # this returned it untouched, so an unmounted volume was fatal from the
    # shell and silently accepted from `lh`. With HF_HUB_OFFLINE set two lines
    # above, that reads as a model missing from a machine that has it.
    existing = environ.get("HF_HOME")
    if existing:
        return existing if usable(existing, min_free_gb) else None
    found = resolve(root if root is not None else environ.get(ROOT_VAR),
                    min_free_gb)
    if found:
        environ["HF_HOME"] = found
    return found


@contextlib.contextmanager
def online():
    """Lift HF_HUB_OFFLINE for the block: the env var and the constant huggingface_hub read at import (#931, RULE #208)."""
    try:
        from huggingface_hub import constants
    except ImportError:
        constants = None
    was = os.environ.get("HF_HUB_OFFLINE")
    restore = constants.HF_HUB_OFFLINE if constants is not None else None
    os.environ["HF_HUB_OFFLINE"] = "0"
    if constants is not None:
        constants.HF_HUB_OFFLINE = False
    try:
        yield
    finally:
        if constants is not None:
            constants.HF_HUB_OFFLINE = restore
        if was is None:
            os.environ.pop("HF_HUB_OFFLINE", None)
        else:
            os.environ["HF_HUB_OFFLINE"] = was
