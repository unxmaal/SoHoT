"""One place for everything this project produces.

THERE WERE FOUR, and one of them was relative:

    out/                  the CLI, relative to whatever directory you ran it in
    ~/localharness-out/   the MCP server
    .logs/                eval runs, mixed in with the service logs
    /tmp/                 whatever anyone was doing at the time

The relative one is the worst. `lh` installs onto PATH and runs from anywhere,
so `out/` scattered artifacts into every directory anyone happened to be
standing in, and a generation you cannot find is a generation you did not make.

    $LOCALHARNESS_HOME              default ~/localharness
      out/                          artifacts: images, audio, svg, pages
      out/mcp/                      artifacts asked for over MCP
      runs/<stamp>-<modality>/      one eval run: its artifacts and results.json
      logs/                         service stdout and stderr

`out` and `logs` are kept apart because a generated artifact and a server's
stderr are different things and only one of them is worth keeping.
"""
from __future__ import annotations

import hashlib
import itertools
import os
from contextlib import contextmanager
import subprocess
import sys
import tempfile
from threading import local
import time
from pathlib import Path

#: Process-local tiebreak. The stamp has millisecond resolution, but a caller
#: can ask for two names inside one millisecond and NEITHER file exists yet, so
#: an existence check alone hands back the same name twice.
_SEQ = itertools.count()

ENV_VAR = "LOCALHARNESS_HOME"
DEFAULT_HOME = Path.home() / "localharness"
#: The home whose gpu lease and generation.lock hold this machine while LOCALHARNESS_HOME is MACHINE_FOR_ENV. #1703.
MACHINE_ENV = "LH_MACHINE_HOME"
MACHINE_FOR_ENV = "LH_MACHINE_FOR"
#: The machine home's LOCALHARNESS_STORE, as it was before the scratch home pinned SQLite. #1703.
MACHINE_STORE_ENV = "LH_MACHINE_STORE"

_seat = local()


def home() -> Path:
    """The single root. Absolute, always: see the module docstring."""
    seated = getattr(_seat, "home", None)
    if seated is not None:
        return seated
    raw = os.environ.get(ENV_VAR)
    return (Path(raw).expanduser().resolve() if raw else DEFAULT_HOME)


def machine_home() -> Path:
    """Where this machine's gpu lease and generation.lock live: LH_MACHINE_HOME for the scratch home it names, else this home. #1703."""
    raw, scratch, here = os.environ.get(MACHINE_ENV), os.environ.get(MACHINE_FOR_ENV), home()
    if raw and scratch and Path(scratch).expanduser().resolve() == here:
        return Path(raw).expanduser().resolve()
    return shared_machine_home() or here


SCHEDULER = "scheduler"
SERVING = "serving"
#: Set (by scripts/launchd.sh, to the SHARED_MACHINE list) in a serving home: its gpu lease and generation.lock are the eval home's. #2418.
SHARED_ENV = "LH_SHARED_MACHINE"
EVAL_HOME_ENV = "LH_EVAL_HOME"
SHARED_NAMES = ("gpu-lease", "generation.lock")


def shared_machine_home() -> Path | None:
    """The eval home whose gpu lease and generation.lock this home shares, when LH_SHARED_MACHINE names them; else None. #2418."""
    named = (os.environ.get(SHARED_ENV) or "").split()
    raw = os.environ.get(EVAL_HOME_ENV)
    if raw and any(n in named for n in SHARED_NAMES):
        return Path(raw).expanduser().resolve()
    return None


def store_owner(serving: bool | None = None) -> Path:
    """The home whose store this home works: the eval home when this is a serving home beside it, else this home. #2541, #1935."""
    raw = os.environ.get(EVAL_HOME_ENV)
    if raw and (role() == SERVING if serving is None else serving) and Path(raw).expanduser().resolve() != home():
        return Path(raw).expanduser().resolve()
    return home()


def serving_dir(serving: bool | None = None) -> Path:
    """Where the machine-wide serving state (probe rows, yielders, cuts, beside marks, reloads, fseventsd readings) lives: under store_owner(), so both homes of a split machine see one copy. #2545, #2322."""
    return store_owner(serving) / SERVING


def home_db() -> Path:
    """The SQLite file of the store this home works, in store_owner(). #2541."""
    return store_owner() / "discovery.db"


def is_scratch() -> bool:
    """Is this a scratch eval home reading the machine's home: its machine home is another, and no serving role shares it. #1711, #2539."""
    bound = os.environ.get(MACHINE_ENV) and os.environ.get(MACHINE_FOR_ENV)
    shares = shared_machine_home() is not None and role() == SERVING and not bound
    return machine_home() != home() and not shares


def labelled(base: str) -> str:
    """`base` with the serving suffix when this home's role is serving: its launchd labels name the home. #2418."""
    return f"{base}-{SERVING}" if role() == SERVING else base


def role() -> str:
    """This machine's LH_ROLE as scripts/launchd.sh keeps it in this home's role file; scheduler when none is kept. #1899."""
    path = home() / "role"
    return (path.read_text(encoding="utf-8").strip() if path.exists() else "") or SCHEDULER


@contextmanager
def seated(where: Path):
    """home() is `where` on this thread meanwhile. #1703."""
    was = getattr(_seat, "home", None)
    _seat.home = Path(where)
    try:
        yield
    finally:
        _seat.home = was


#: The checkout this code was imported from.
REPO = Path(__file__).resolve().parents[1]
#: Set to 1 to let a non-deploy checkout migrate the live store anyway. #455.
ALLOW_MIGRATE_ENV = "LH_ALLOW_MIGRATE"


def is_live(path: Path) -> bool:
    """Is this the store the deployed services use: discovery.db under the default home."""
    return Path(path).resolve() == (DEFAULT_HOME / "discovery.db").resolve()


_asking = local()
#: Seconds the deploy path lookup is remembered: a status build asks it hundreds of times, one bash start each. #2188.
DEPLOY_LINK_TTL_S = 30.0
LAUNCHD_ENV = "LH_"
_deploy_seen: dict = {}


def deploy_checkout() -> Path | None:
    """Where the services run from, as scripts/launchd.sh defines it; None without launchd."""
    link = deploy_link()
    return link.resolve() if link is not None else None


def deploy_link() -> Path | None:
    """scripts/launchd.sh's DEPLOY as it names it: a release link once queue deploys run (#1506); None without launchd."""
    if sys.platform == "win32" or getattr(_asking, "now", False):
        return None  # the cut a timed-out lookup records asks again; it must not wait another timeout
    from harness import cuts
    script = REPO / "scripts" / "launchd.sh"
    try:
        seen = script.stat()
    except OSError:
        seen = None
    key = (str(script), seen and (seen.st_mtime_ns, seen.st_size), tuple(sorted((k, v) for k, v in os.environ.items() if k.startswith(LAUNCHD_ENV))), os.environ.get(ENV_VAR))
    hit = _deploy_seen.get(key)
    if hit is not None and time.monotonic() - hit[0] < DEPLOY_LINK_TTL_S:
        return hit[1]
    _asking.now = True
    try:
        with cuts.timeout("harness/paths.py:deploy_link->subprocess.run(timeout)", "the deploy path lookup"):
            out = subprocess.run(["bash", str(script), "deploy-path"], capture_output=True, text=True, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        _asking.now = False
    got = out.stdout.strip()
    _deploy_seen[key] = (time.monotonic(), Path(got) if got else None)
    return _deploy_seen[key][1]


def runs_elsewhere() -> Path | None:
    """The deploy checkout, when this machine has one and this code is not it."""
    deploy = deploy_checkout()
    if deploy is None or deploy == REPO or not (deploy / ".git").exists():
        return None
    return deploy


def live_from_elsewhere(path: Path) -> bool:
    """Is `path` the live store while this code is not the deploy checkout: rows written here would pass for its work."""
    return is_live(path) and runs_elsewhere() is not None


class LiveHomeRefused(RuntimeError):
    """An eval or probe was pointed at the live home without saying it means to write it. #1346"""


#: Set by an eval or probe that must read this home: it then records no cut or usage rows. #1346
EVAL_ENV = "LH_EVAL_RUN"


def evaluating() -> bool:
    return os.environ.get(EVAL_ENV) == "1"


def eval_home(scratch: Path | None = None, *, live: bool = False, reads_live: bool = False) -> Path:
    """The home an eval or probe runs in: a scratch one unless a non-live home was named, `live`, or `reads_live`. #1346"""
    from harness import purpose
    purpose.set_process(purpose.EVAL)
    if live:
        return home()
    if reads_live:
        os.environ[EVAL_ENV] = "1"
        return home()
    if os.environ.get(ENV_VAR):
        if is_live(home() / "discovery.db"):
            raise LiveHomeRefused(f"{ENV_VAR} names the live home {home()}; an eval or probe writes only a "
                                  f"scratch home unless told to write the live one (--live-home)")
        return home()
    return scratch_home(Path(scratch) if scratch else Path(tempfile.mkdtemp(prefix="soh-eval-")))


def is_live_release() -> bool:
    """Does this code run from the release the deploy link names; False when no link can be read, the safe side. #2603"""
    deploy = deploy_checkout()
    return deploy is not None and deploy == REPO


def scratch_unless_live(opt_in: bool = False) -> Path | None:
    """Fall into this checkout's scratch home when the home is the live one and this is not the live release; None when it stays. #2603"""
    if opt_in or not is_live(home() / "discovery.db") or is_live_release():
        return None
    where = REPO / "tmp" / "scratch-home"
    try:
        return scratch_home(where)
    except OSError:
        return scratch_home(Path(tempfile.gettempdir()) / f"soh-scratch-{hashlib.sha1(str(REPO).encode()).hexdigest()[:10]}")


class NoMachineHome(RuntimeError):
    """A scratch home was asked for that is the machine home itself, so nothing would be read from the machine. #1867"""


def scratch_home(where: Path) -> Path:
    """Make `where` this process's home, reading the machine's lock, lease, plan and adoptions from the home it replaces. #1867"""
    where = Path(where).expanduser().resolve()
    if is_live(where / "discovery.db"):
        raise LiveHomeRefused(f"{where} is the live home, not a scratch one")
    machine = Path(os.environ.get(MACHINE_ENV) or home()).expanduser().resolve()
    if machine == where:
        raise NoMachineHome(f"{where} is the machine home ({ENV_VAR} or {MACHINE_ENV}), not a scratch one; "
                            f"name a scratch home other than the home whose services it should reach")
    where.mkdir(parents=True, exist_ok=True)
    os.environ.update(scratch_env(where))
    return where


def scratch_env(where: Path) -> dict[str, str]:
    """The variables that make `where` a scratch home reading this machine's gpu lease from the home it replaces. #2317"""
    from harness import store
    where = Path(where).expanduser().resolve()
    machine = Path(os.environ.get(MACHINE_ENV) or home()).expanduser().resolve()
    # A scratch home's store is its own SQLite file, even where LOCALHARNESS_STORE names a shared Postgres. #1579.
    return {MACHINE_ENV: str(machine), MACHINE_FOR_ENV: str(where), MACHINE_STORE_ENV: os.environ.get(store.BACKEND_ENV, ""),
            ENV_VAR: str(where), store.BACKEND_ENV: store.SQLITE}


def unbound_scratch() -> bool:
    """LOCALHARNESS_HOME was set by hand to a home that is not live, with no machine home bound to it; the serving home beside its eval home is not one. #1867, #2552"""
    return (bool(os.environ.get(ENV_VAR)) and not os.environ.get(MACHINE_ENV) and not is_live(home() / "discovery.db")
            and store_owner() == home())


def _sub(name: str) -> Path:
    d = home() / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def outputs() -> Path:
    """Artifacts a person or an agent asked for and will want again."""
    return _sub("out")


def runs() -> Path:
    """Eval runs, one directory each."""
    return _sub("runs")


def unused_run(stamp: str, suffix: str = "") -> Path:
    """A run directory under runs() that no other run holds, created here: stamp, then stamp.2, stamp.3, ... #1443."""
    n = 1
    while True:
        got = runs() / f"{stamp}{f'.{n}' if n > 1 else ''}{suffix}"
        try:
            got.mkdir(parents=True)
            return got
        except FileExistsError:
            n += 1


def logs() -> Path:
    """Service stdout and stderr. Not outputs; deletable at any time."""
    return _sub("logs")


def stamp() -> str:
    """Sortable, and unique to the millisecond.

    Milliseconds because two `lh image` calls a second apart must not overwrite
    each other, and losing a generation to a name collision is the kind of thing
    noticed much later, if at all.
    """
    return time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"


def artifact(kind: str, suffix: str, where: Path | None = None) -> Path:
    """`<out>/image-20260907-142233-041.png`."""
    base = where if where is not None else outputs()
    base.mkdir(parents=True, exist_ok=True)
    while True:
        out = base / f"{kind}-{stamp()}-{next(_SEQ):04d}{suffix}"
        # The counter settles same-process collisions; the existence check
        # settles two processes writing into one directory.
        if not out.exists():
            return out


def new_run(modality: str) -> Path:
    """A directory for one eval run, named so `ls` reads chronologically."""
    while True:
        d = runs() / f"{stamp()}-{next(_SEQ):04d}-{modality}"
        if not d.exists():
            d.mkdir(parents=True)
            return d
