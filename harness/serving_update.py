"""Move the split serving home to the eval home's release by hand, and read what a `--with-serving` deploy needs before it switches (#2553, #2322)."""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

try:
    import fcntl
except ImportError:  # Windows runs no launchd, so no serving home to lock
    fcntl = None

from harness import cuts, deploy, deploy_switch, paths, proc_identity, store
from harness.serving_release import Unreadable, behind, layout as serving_layout, line, linked, previous_of, record, release_of as _release, report, serving_home  # noqa: F401

#: How long a wait for a running update, or for the gateway and the machine lock to go idle, lasts before it refuses with nothing stopped.
IDLE_WAIT_S = 900.0
POLL_S = 5.0
CURRENT, UPDATED, REFUSED, ROLLED_BACK, KEPT, BROKEN = "current", "updated", "refused", "rolled back", "kept", "broken"
NONE = "none"
OK = (CURRENT, UPDATED, NONE)
LOCK = "serving-update.lock"
SPLIT_ENV = "LH_EVAL_SPLIT"
#: The serving home's moves go through deploy_switch.serving_forward and its rollback, so a deploy and this command run one code path.
COMMAND = "soh deploy serving-update"


class Busy(RuntimeError):
    """Another serving update holds the lock."""


def _holder_file(eval_home: Path | str) -> Path:
    return Path(eval_home) / (LOCK + ".holder")


def lock_holder(eval_home: Path | str) -> str:
    """Who holds the lock, from the file the holder wrote beside it: 'pid N (command), state'; '' when no file is there, and a said-so when it is there and cannot be read."""
    path = _holder_file(eval_home)
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
        pid = int(rec["pid"])
    except FileNotFoundError:
        return ""
    except (OSError, ValueError, KeyError, TypeError):
        return f"a holder whose record {path.name} cannot be read"
    same = proc_identity.same(rec["identity"]) if isinstance(rec.get("identity"), dict) else None
    if same is False or (same is None and proc_identity.started(pid) == ""):
        state = "no longer running (or its pid is another process now)"
    elif same is None:
        state = "state unknown (its identity was not recorded)"
    else:
        stopped = proc_identity.stopped(pid)
        state = "state unknown" if stopped is None else ("stopped (suspended), so it will not finish until resumed with fg or ended with kill" if stopped else "running")
    return f"pid {pid} ({str(rec.get('cmd') or '')[:120]}), {state}"


@contextlib.contextmanager
def exclusive(eval_home: Path | str, record_holder: bool = True):
    """The one lock a manual update holds from its plan to the end of its rollback, and a deploy from before it migrates to its hand-off; a dead holder frees it."""
    path = Path(eval_home) / LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        if fcntl is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                who = lock_holder(eval_home)
                raise Busy(f"a serving update is running ({path}{'; held by ' + who if who else ''})") from exc
        if record_holder:
            deploy_switch.save(_holder_file(eval_home), {"pid": os.getpid(), "cmd": " ".join(sys.argv), "since": time.time(),
                                                                      "identity": proc_identity.identity(os.getpid())})
        try:
            yield
        finally:
            if record_holder:
                _holder_file(eval_home).unlink(missing_ok=True)


def running(eval_home: Path | str) -> bool:
    try:
        with exclusive(eval_home, record_holder=False):
            return False
    except Busy:
        return True


def home_or_why(eval_home: Path | str | None = None) -> tuple[Path | None, str]:
    """The serving home and '', or None and why it cannot be told (the role file is there and unreadable): nothing moves on a guess."""
    try:
        return serving_home(eval_home), ""
    except Unreadable as exc:
        return None, f"{exc}, so whether a serving home exists is unknown; nothing was changed"


def hold(stack: contextlib.ExitStack, eval_home: Path | str, clock=time.monotonic, sleep=time.sleep, say=None) -> str:
    """Take the lock into `stack`, waiting for a running update as long as one can run; '' once held, else why not. A machine without a serving home takes none.

    The first wait names the holder; a holder that is suspended is not waited for, since it cannot finish."""
    home, bad = home_or_why(eval_home)
    if bad:
        return bad
    if home is None:
        return ""
    limit = deploy_switch.deadline({"serving": 1}) + IDLE_WAIT_S
    end, said = clock() + limit, False
    while True:
        try:
            stack.enter_context(exclusive(eval_home))
            return ""
        except Busy as exc:
            if "stopped (suspended)" in str(exc):
                return f"{exc}; nothing was changed, and the deploy can be queued again once it is resumed or ended"
            if clock() >= end:
                return f"{exc} and still was after the longest an update can take; nothing was changed, and the deploy can be queued again"
            if not said and say is not None:
                say(f"waiting up to {limit:.0f} s for a running serving update: {exc}")
                said = True
            sleep(POLL_S)


def layout_problem(home: Path) -> str:
    """Why the serving link cannot be moved: its `deploy` is a checkout, not a link into the eval home's releases. #2553."""
    if serving_layout(home) == "link":
        return ""
    return (f"the serving home's {home / 'deploy'} is a {serving_layout(home)}, not a link into the eval home's releases, so a switch cannot "
            f"move it: run `soh serving link` once (reversible) to make it one")


def _built(release: Path) -> bool:
    return (release / ".git").exists() and (release / "scripts" / "launchd.sh").is_file()


def schema_problem(have: int, want: int, eval_home: Path | str | None = None, sha: str = "") -> str:
    """Why a deploy that moves the store from schema `have` to `want` must not switch without the serving home: its release cannot read it. #2553."""
    from harness import workqueue as wq
    home = serving_home(eval_home)
    if home is None or want <= have:
        return ""
    speaks = wq.code_schema(_release(home / "deploy"))
    if speaks is None or speaks >= want:
        return ""
    return (f"this deploy migrates the store to schema {want} and the serving home's release "
            f"{_release(home / 'deploy').name} speaks {speaks}: its units would refuse the store; "
            f"run `soh deploy now {sha or '<sha>'} --with-serving` to switch both homes in one deploy")


def _marker() -> Path:
    from harness import workqueue as wq
    return wq.root() / "deploy-serving-refused"


def _serving_now(eval_home: Path | str | None = None) -> str:
    home, _bad = home_or_why(eval_home)
    return _release(home / "deploy").name if home else ""


def refused(sha: str) -> str:
    """Why `sha` is not queued again: its deploy was refused for the serving schema, with the serving home on the release it is on now. #2553."""
    import json
    try:
        got = json.loads(_marker().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(got.get("why") or "") if isinstance(got, dict) and got.get("sha") == sha and got.get("serving") == _serving_now() else ""


def mark_refused(sha: str, why: str) -> bool:
    """Remember the refusal of `sha` for the serving release it met; True the first time, so the alert goes once per sha."""
    import json
    new = not refused(sha)
    if new:
        _marker().write_text(json.dumps({"sha": sha, "why": why, "serving": _serving_now()}), encoding="utf-8")
    return new


def clear_refused() -> None:
    _marker().unlink(missing_ok=True)


def _gate(eval_home: Path) -> str:
    from harness import live_gate
    return live_gate.refusal(eval_home, "launchd.sh reinstall of the serving home")


def _loops(home: Path) -> list:
    from harness import sweep_guard
    return sweep_guard.running(home)


def _env_problem(path: Path) -> str:
    from harness import install_env
    return install_env.problem(path)


def _schema() -> int | None:
    from harness import memory_store as ms
    try:
        return deploy._schema_now(ms.db_path())
    except Exception:  # noqa: BLE001 - an unreadable store is a refusal, said by the caller
        return None


def _held() -> str:
    from harness import delegate
    return delegate.busy()


def _in_flight() -> int | None:
    from harness import completion, gateway_switch
    return gateway_switch.in_flight(completion.DEFAULT_GATEWAY)


def _deploying() -> str:
    got = deploy.activity(time.time())
    return f"deploy {got['id']} is switching the eval home" if got and got["running"] else ""


def _split(eval_home: Path, *releases: Path) -> str:
    """Why an eval reinstall would leave the eval watchdog acting on the gateway beside the serving one: the split is not recorded or a release cannot keep it. #2551."""
    if deploy_switch.read_install_env(eval_home / deploy_switch.INSTALL_ENV).get(SPLIT_ENV) != "1":
        return (f"{eval_home / deploy_switch.INSTALL_ENV} does not record {SPLIT_ENV}=1, so an eval reinstall would start its own "
                f"gateway and watchdog beside the serving home's: run scripts/launchd.sh install once from the owner's shell with it set")
    for rel in releases:
        try:
            ok = SPLIT_ENV in (rel / "scripts" / "launchd.sh").read_text(encoding="utf-8")
        except OSError:
            ok = False
        if not ok:
            return f"release {rel.name} predates the split serving role ({SPLIT_ENV} is not in its launchd.sh), so reinstalling it would put both watchdogs on the gateway"
    return ""


@dataclass
class Checks:
    """What the update asks the machine before it stops anything; tests plant their own."""
    gate: Callable[[Path], str] = field(default_factory=lambda: _gate)
    loops: Callable[[Path], list] = field(default_factory=lambda: _loops)
    env_problem: Callable[[Path], str] = field(default_factory=lambda: _env_problem)
    schema: Callable[[], int | None] = field(default_factory=lambda: _schema)
    held: Callable[[], str] = field(default_factory=lambda: _held)
    in_flight: Callable[[], int | None] = field(default_factory=lambda: _in_flight)
    deploying: Callable[[], str] = field(default_factory=lambda: _deploying)
    split: Callable[..., str] = field(default_factory=lambda: _split)


@dataclass
class Steps:
    """The commands the update runs, each in a release; tests plant their own. The install is `reinstall`, never `install`: that one asks the deploy guard about origin/main."""
    probe: list = field(default_factory=lambda: ["bash", "scripts/launchd.sh", "probe"])
    #: Read-only: --no-sync leaves the release's venv alone, and `verify` writes no plan where `check` does. #2553.
    interactive: list = field(default_factory=lambda: ["uv", "run", "--no-sync", "python", "-m", "harness.interactive", "verify"])
    #: For a release that predates `verify`: it only reads the plan, so a release that cannot plan is still found.
    interactive_old: list = field(default_factory=lambda: ["uv", "run", "--no-sync", "python", "-m", "harness.interactive", "plan"])
    lan: list = field(default_factory=lambda: ["bash", "scripts/lan-probe.sh"])
    nodes: list = field(default_factory=lambda: ["uv", "run", "--no-sync", "python", "-m", "harness.nodes", "check"])
    install: list = field(default_factory=lambda: ["bash", "scripts/launchd.sh", "reinstall"])
    audit: list = field(default_factory=lambda: ["bash", "scripts/launchd.sh", "audit-units"])
    lanes: list = field(default_factory=lambda: [*deploy.SOH, "serving", "--adopted"])
    smoke: list = field(default_factory=lambda: ["bash", "scripts/smoke.sh"])
    alert: list = field(default_factory=lambda: ["bash", "scripts/monit-alert.sh", "deploy"])


@dataclass
class Plan:
    eval_home: Path
    home: Path | None = None
    link: Path | None = None
    target: Path | None = None
    previous: Path | None = None
    why: list = field(default_factory=list)
    rolls_back: bool = False
    current: bool = False


def plan(eval_home: Path, checks: Checks, target: Path | None = None, have: int | None = None) -> Plan:
    """Every reason the move, or the rollback it may need, would be refused, read without stopping or writing anything.

    With `target` (a release a deploy has built and not yet switched to) and `have` (the store's schema as it stands) it reads what can be known before the switch."""
    from harness import workqueue as wq
    p = Plan(eval_home=eval_home)
    p.home = serving_home(eval_home)
    if p.home is None:
        p.why.append(f"no serving home beside {eval_home}: install one with LH_ROLE=serving scripts/launchd.sh install")
        return p
    p.link = p.home / "deploy"
    p.target = _release(target) if target else _release(eval_home / "deploy")
    try:
        p.previous = previous_of(p.home)
    except Unreadable as exc:
        p.why.append(f"{exc}, so the release a move would go back to is unknown; nothing was changed")
        return p
    bad = layout_problem(p.home)
    if bad:
        p.why.append(bad)
        return p
    if p.target.parent != eval_home / "releases":
        p.why.append(f"the eval home's deploy link names {p.target}, not a release under {eval_home / 'releases'}")
    elif not _built(p.target):
        p.why.append(f"the eval home's release {p.target.name} is missing or not built")
    rec = record(p.home)
    unfinished = bool(rec) and rec.get("outcome", "") in ("", "kept", "broken") and bool(rec.get("stage"))
    p.current = target is None and _release(p.link) == p.target and not unfinished
    if p.current or p.why:
        return p
    for refusal in (checks.deploying() if target is None else "", checks.gate(eval_home), checks.env_problem(p.home / "install.env")):
        if refusal:
            p.why.append(refusal)
    found = checks.loops(p.home)
    if found:
        from harness import sweep_guard
        p.why.append("launchd.sh reinstall would refuse: " + "; ".join(sweep_guard.describe(r) for r in found))
    have, want = (checks.schema() if have is None and target is None else have), wq.code_schema(p.target)
    if target is None:
        if have is None or want is None:
            p.why.append(f"cannot tell the store's schema ({have}) against the release's ({want})")
        elif want != have:
            p.why.append(f"release {p.target.name} speaks schema {want} and the store is at {have}: a serving unit on it "
                         f"would {'migrate the store itself' if want > have else 'refuse the store'}")
    if not _built(p.previous):
        p.why.append(f"the serving home's release {p.previous} is missing, so no rollback is possible; "
                     f"{'reinstall it from the eval home first or ' if p.previous.exists() else ''}"
                     f"relink {p.link} to a release that exists")
    else:
        speaks = wq.code_schema(p.previous)
        p.rolls_back = p.previous != p.target and speaks is not None and have is not None and speaks >= have
    return p


def quiet(checks: Checks) -> str:
    """'' when no request is in flight on the gateway and nothing holds the machine lock, else what is."""
    busy = checks.in_flight()
    if busy is None:
        return "the gateway will not say whether requests are in flight"
    if busy:
        return f"{busy} request(s) in flight on the gateway"
    return checks.held()


def _wait(until: Callable[[], str], limit: float, clock, sleep, say=lambda _m: None) -> str:
    """'' once `until` says nothing, else its last word when `limit` seconds have passed."""
    end = clock() + limit
    while True:
        now = until()
        if not now:
            return ""
        if clock() >= end:
            return now
        say(f"waiting: {now}")
        sleep(POLL_S)


def idle(checks: Checks, clock=time.monotonic, sleep=time.sleep, what: str = "the serving home") -> str:
    """'' once the gateway and machine lock are idle, else why not after IDLE_WAIT_S; nothing is stopped by then."""
    why = _wait(lambda: quiet(checks), IDLE_WAIT_S, clock, sleep)
    if why:
        cuts.cut("harness/serving_update.py:IDLE_WAIT_S", f"{what} waiting for idle lanes", kept=0, dropped=1)
        return f"not idle after {IDLE_WAIT_S:.0f} s: {why}; nothing was stopped, and it can be run again"
    return ""


def role_env(eval_home: Path, home: Path) -> dict:
    """What makes launchd.sh act on the serving home: its role, home, the eval home and the store backend."""
    return {"LH_ROLE": paths.SERVING, paths.ENV_VAR: str(home), paths.EVAL_HOME_ENV: str(eval_home), store.BACKEND_ENV: store.backend()}


def move(eval_home: Path, home: Path, target: Path, previous: Path, steps: Steps) -> dict:
    """The serving half of a switch record: where its link goes and what runs there, forward and back."""
    return {"home": str(home), "link": str(home / "deploy"), "target": str(target), "previous": str(previous),
            "install": steps.install, "verify": [steps.audit, steps.lanes, steps.smoke], "verify_back": [steps.audit, steps.smoke],
            "install_env": str(home / deploy_switch.INSTALL_ENV), "env": role_env(eval_home, home), "stage": "", "outcome": ""}


def _probe(argv: list, cwd: Path, log, environ: dict) -> tuple[int | None, str]:
    rc, why = deploy_switch.run(argv, str(cwd), deploy.PROBE_TIMEOUT_S, log, environ=environ)
    if isinstance(why, deploy_switch.TimedOut):
        cuts.cut("harness/deploy.py:PROBE_TIMEOUT_S", f"serving preflight {' '.join(map(str, argv[-2:]))}", kept=0, dropped=1)
    return rc, why


def _probes(releases, steps: Steps, log, environ: dict, store_from=None) -> str:
    """'' when launchd.sh probe, the interactive check, the LAN probe and the nodes check pass, read-only, from each release, else why.

    The interactive check opens the store, which a release ahead of it would try to migrate and the live-store guard refuses (LiveStoreRefused,
    on SQLite and Postgres alike); it runs only from the releases in `store_from`."""
    for where in releases:
        for argv in (steps.probe, steps.interactive, steps.lan, steps.nodes):
            if argv is steps.interactive and store_from is not None and where not in store_from:
                continue
            rc, why = _probe(argv, where, log, environ)
            if argv is steps.interactive and rc == 2:
                rc, why = _probe(steps.interactive_old, where, log, environ)
            if rc != 0:
                return f"{where.name}: {' '.join(map(str, argv[-2:]))} {why or f'exited rc {rc}'}"
    return ""


def preflight(release: Path, eval_home: Path | str, previous: Path, have: int, log, steps: Steps | None = None,
              checks: Checks | None = None) -> str:
    """Why a `--with-serving` deploy of `release` must not switch, read before it stops, writes or migrates anything; '' when it may. #2553."""
    steps, checks, eval_home = steps or Steps(), checks or Checks(), Path(eval_home)
    if serving_home(eval_home) is None:
        return ""
    p = plan(eval_home, checks, target=release, have=have)
    why = list(p.why)
    if p.home and not why:
        if not p.rolls_back:
            why.append(f"the serving home's release {p.previous.name} cannot read the store as it stands (schema {have}), so a rollback "
                       f"could not put it back")
        split = checks.split(eval_home, _release(release), _release(previous))
        if split:
            why.append(split)
    if why:
        return "the serving home would not survive this deploy: " + "; ".join(why)
    from harness import workqueue as wq
    # A migrating release meets the store only after its migration; its own check is the reinstall's, and a failure there rolls back.
    reads = (p.previous,) if (wq.code_schema(p.target) or 0) > have else (p.target, p.previous)
    got = _probes((p.target, p.previous), steps, log, deploy_switch.serving_env({"env": role_env(eval_home, p.home), "install_env": str(p.home / deploy_switch.INSTALL_ENV)}),
                  store_from=reads)
    return f"the serving home would not survive this deploy: {got}" if got else ""


def _log(home: Path):
    (home / "logs").mkdir(parents=True, exist_ok=True)
    return open(home / "logs" / "serving-update.log", "a", encoding="utf-8")


def _term_handlers():
    """A TERM or HUP kills the running step before it ends this process, so no reinstall is left beside a dead update."""
    if threading.current_thread() is not threading.main_thread():
        return []
    old = []
    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is not None:
            old.append((sig, signal.signal(sig, deploy_switch._on_term)))
    return old


def update(eval_home: Path | str | None = None, *, steps: Steps | None = None, checks: Checks | None = None,
           clock=time.monotonic, sleep=time.sleep, say=print) -> dict:
    """Move the serving home to the eval home's release: refusals and idleness first, then flip, reinstall, verify, or back."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    home, bad = home_or_why(eval_home)
    if bad:
        return {"outcome": REFUSED, "detail": bad}
    if home is None:
        return {"outcome": NONE, "detail": f"no serving home beside {eval_home}: nothing to update"}
    old = _term_handlers()
    try:
        with exclusive(eval_home):
            return _update(eval_home, steps or Steps(), checks or Checks(), clock, sleep, say)
    except Busy as exc:
        return {"outcome": REFUSED, "detail": str(exc)}
    finally:
        for sig, handler in old:
            signal.signal(sig, handler)


def _update(eval_home: Path, steps: Steps, checks: Checks, clock, sleep, say) -> dict:
    p = plan(eval_home, checks)
    if p.why:
        return {"outcome": REFUSED, "detail": "; ".join(p.why)}
    if p.current:
        return {"outcome": CURRENT, "detail": f"the serving home already runs {p.target.name}"}
    waited = _wait(lambda: quiet(checks), IDLE_WAIT_S, clock, sleep, say)
    if waited:
        cuts.cut("harness/serving_update.py:IDLE_WAIT_S", "the serving update waiting for idle lanes", kept=0, dropped=1)
        return {"outcome": REFUSED, "detail": f"not idle after {IDLE_WAIT_S:.0f} s: {waited}; nothing was stopped"}
    p = plan(eval_home, checks)
    if p.why or p.current:
        return {"outcome": REFUSED, "detail": "; ".join(p.why)} if p.why else {"outcome": CURRENT, "detail": "the serving home is current"}
    sv = move(eval_home, p.home, p.target, p.previous, steps)
    rec = {"id": "", "serving": sv, "alert": steps.alert, "previous": str(p.previous), "sha": p.target.name}
    environ = deploy_switch.serving_env(sv)
    with _log(p.home) as log:
        log.write(f"=== serving update {p.previous.name} -> {p.target.name} {time.strftime('%Y-%m-%dT%H:%M:%S')} ===\n")
        orphan = deploy_switch.reap_orphan(sv)
        if orphan:
            log.write(f"--- {orphan}\n")
        why = _probes((p.target, p.previous), steps, log, environ)
        if why:
            return {"outcome": REFUSED, "detail": f"{why}; nothing was stopped"}
        end = time.monotonic() + deploy_switch.deadline(rec)
        try:
            why = deploy_switch.serving_forward(rec, log, end)
        except Exception as exc:  # noqa: BLE001 - anything after the flip ends verified, rolled back, or recorded and alerted
            why = f"{type(exc).__name__}: {exc}"
        except BaseException as exc:
            deploy_switch.sv_save(sv, outcome="")
            _alert(steps, p.previous, f"serving update to {p.target.name} was interrupted ({type(exc).__name__}) after the link "
                                      f"moved; `{COMMAND}` finishes or undoes it", log, environ)
            raise
        if not why:
            return {"outcome": UPDATED, "detail": f"serving home moved from {p.previous.name} to {p.target.name}"}
        return _back(p, rec, why, steps, log, environ, end)


def _back(p: Plan, rec: dict, why: str, steps: Steps, log, environ: dict, end: float) -> dict:
    """The new release failed `why`: put the previous one back, unless it cannot read the store or there is none to go to, then say so and alert."""
    sv = rec["serving"]
    log.write(f"--- failed: {why}\n")
    if not p.rolls_back:
        deploy_switch.sv_save(sv, stage="kept", outcome="kept")
        out = {"outcome": KEPT, "detail": f"{why}; {'the previous release ' + p.previous.name + ' cannot read the store' if p.previous != p.target else 'there is no earlier release to go back to'}, so "
                                          f"{p.target.name} keeps the link and its units; read {p.home / 'logs' / 'serving-update.log'}, "
                                          f"fix what failed, and run `{COMMAND}` again"}
    else:
        try:
            deploy_switch.flip(p.link, p.previous)
            deploy_switch.sv_save(sv, stage="flipped back")
            bad = deploy_switch.serving_reinstall(rec, log, end) or deploy_switch.serving_check(rec, log, end)
        except Exception as exc:  # noqa: BLE001 - a rollback that raises is recorded and alerted like one that fails
            bad = f"{type(exc).__name__}: {exc}"
        if bad:
            deploy_switch.sv_save(sv, stage="rollback failed", outcome="broken")
            out = {"outcome": BROKEN, "detail": f"{why}; the rollback to {p.previous.name} failed too: {bad}; the serving home needs the owner"}
        else:
            deploy_switch.sv_save(sv, stage="rolled back", outcome="rolled back")
            out = {"outcome": ROLLED_BACK, "detail": f"{why}; the serving home is back on {p.previous.name}"}
    _alert(steps, p.previous, f"serving update to {p.target.name} {out['outcome']}: {out['detail']}", log, environ)
    return out


def _alert(steps: Steps, cwd: Path, message: str, log, environ: dict) -> None:
    log.write(f"--- alert: {message}\n")
    extra = {"MONIT_SERVICE": "serving-update", "MONIT_EVENT": "failed", "MONIT_DESCRIPTION": message}
    try:
        subprocess.run([str(a) for a in steps.alert], cwd=str(cwd), stdout=log, stderr=subprocess.STDOUT,
                       env={**environ, **extra}, timeout=deploy_switch.ALERT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        log.write(f"alert did not run: {exc}\n")
