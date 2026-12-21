"""Update the split serving home to the release the eval home serves, refusing before it stops anything a rollback could not survive (#2553, #2322)."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

try:
    import fcntl
except ImportError:  # Windows runs no launchd, so no serving home to lock
    fcntl = None

from harness import atomic_file, cuts, deploy, deploy_switch, paths, proc_identity, store

#: How long the update waits for the gateway and the machine lock to go idle before it refuses with nothing stopped.
IDLE_WAIT_S = 900.0
#: 1 makes a deploy run the update after its switch; 0 leaves the serving home to the owner.
AFTER_DEPLOY = 0
POLL_S = 5.0
RECORD = "serving-update.json"
SUFFIX = "-serving"
CURRENT, UPDATED, REFUSED, ROLLED_BACK, KEPT, BROKEN = "current", "updated", "refused", "rolled back", "kept", "broken"
NONE = "none"
OK = (CURRENT, UPDATED, NONE)
LOCK = "serving-update.lock"
#: Set by the deploy switch for the update it runs: the store is already migrated, so the update goes on past a busy gateway.
FOR_DEPLOY_ENV = deploy_switch.SERVING_FOR_ENV
#: What an unfinished record leaves behind for a re-run, and what prune keeps the releases of.
OPEN = ("", KEPT, BROKEN)


def serving_home(eval_home: Path | str | None = None) -> Path | None:
    """The serving home installed beside `eval_home` (its role file says serving and it has a deploy link), else None."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    home = eval_home.with_name(eval_home.name + SUFFIX)
    try:
        said = (home / "role").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    link = home / "deploy"
    return home if said == paths.SERVING and (link.is_symlink() or link.exists()) else None


def _release(link: Path) -> Path:
    return Path(os.path.realpath(link))


def linked(eval_home: Path | str | None = None) -> set[Path]:
    """The releases prune must keep: the one the serving link names, and an open update's previous and target, running or not. #2553."""
    home = serving_home(eval_home)
    if not home:
        return set()
    out = {_release(home / "deploy")}
    rec = _record(home)
    if rec and rec.get("outcome") in OPEN:
        out |= {_release(Path(rec[k])) for k in ("previous", "target") if rec.get(k)}
    return out


class Busy(RuntimeError):
    """Another serving update holds the lock."""


@contextlib.contextmanager
def exclusive(eval_home: Path | str):
    """The one lock a serving update holds from its plan to the end of its rollback; a dead holder frees it. #2553."""
    path = Path(eval_home) / LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        if fcntl is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise Busy(f"another serving update is running ({path})") from exc
        yield


def running(eval_home: Path | str) -> bool:
    try:
        with exclusive(eval_home):
            return False
    except Busy:
        return True


def _built(release: Path) -> bool:
    return (release / ".git").exists() and (release / "scripts" / "launchd.sh").is_file()


def _order(p: Path) -> int:
    return deploy._order(p)


def behind(release: Path, live: Path) -> int | None:
    """Releases built after `release` up to the live one; None when they are not siblings in one releases directory."""
    if release.parent != live.parent or not release.parent.is_dir():
        return None
    return sum(1 for d in release.parent.iterdir() if d.is_dir() and _order(release) < _order(d) <= _order(live))


def _head(release: Path) -> str:
    return deploy.head_of(release) if release.exists() else ""


def _record(home: Path) -> dict:
    try:
        got = json.loads((home / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _save(home: Path, rec: dict) -> None:
    home.mkdir(parents=True, exist_ok=True)
    tmp = home / f".{RECORD}.{os.getpid()}"
    tmp.write_text(json.dumps(rec, sort_keys=True), encoding="utf-8")
    atomic_file.replace(tmp, home / RECORD)


def report(eval_home: Path | str | None = None) -> dict | None:
    """Which release the serving home runs against the eval home's, and how far behind; None without a serving home. #2553."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    home = serving_home(eval_home)
    if home is None:
        return None
    ran, live = _release(home / "deploy"), _release(eval_home / "deploy")
    rec = _record(home)
    return {"home": str(home), "release": str(ran), "sha": _head(ran), "live": str(live), "live_sha": _head(live),
            "behind": behind(ran, live), "current": ran == live,
            "interrupted": rec if rec and not rec.get("outcome") else None}


def line(rep: dict) -> str:
    out = f"serving home runs {Path(rep['release']).name} ({rep['sha'][:12] or 'unknown'}), "
    if rep["current"]:
        out += "the release the eval home serves"
    else:
        n = rep["behind"]
        out += (f"{n} release(s) behind the eval home's {Path(rep['live']).name} ({rep['live_sha'][:12] or 'unknown'})"
                if n is not None else f"not the eval home's {Path(rep['live']).name}, and not beside it to count")
        out += ": soh deploy serving-update moves it"
    if rep["interrupted"]:
        out += f"; an update to {Path(str(rep['interrupted'].get('target', ''))).name} was interrupted at {rep['interrupted'].get('stage', '')}"
    return out


def schema_problem(have: int, want: int, eval_home: Path | str | None = None, sha: str = "") -> str:
    """Why a deploy that moves the store from schema `have` to `want` must not switch on its own: the serving release cannot read it. #2553."""
    from harness import workqueue as wq
    home = serving_home(eval_home)
    if home is None or want <= have:
        return ""
    speaks = wq.code_schema(_release(home / "deploy"))
    if speaks is None or speaks >= want:
        return ""
    return (f"this deploy migrates the store to schema {want} and the serving home's release "
            f"{_release(home / 'deploy').name} speaks {speaks}: its units would refuse the store; "
            f"run `soh deploy now {sha or '<sha>'} --with-serving` to deploy it and update the serving home straight after")


def _marker() -> Path:
    from harness import workqueue as wq
    return wq.root() / "deploy-serving-refused"


def refused(sha: str) -> str:
    """Why `sha` is not queued again: its deploy was refused for the serving schema and nothing has changed since. #2553."""
    try:
        got = json.loads(_marker().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(got.get("why") or "") if isinstance(got, dict) and got.get("sha") == sha else ""


def mark_refused(sha: str, why: str) -> bool:
    """Remember the refusal of `sha`; True the first time, so the alert goes once per sha."""
    new = not refused(sha)
    if new:
        _marker().write_text(json.dumps({"sha": sha, "why": why}), encoding="utf-8")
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
    mine = os.environ.get(FOR_DEPLOY_ENV, "")
    return f"deploy {got['id']} is switching the eval home" if got and got["running"] and str(got["id"]) != mine else ""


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
    alive: Callable[[int], bool] = field(default_factory=lambda: deploy.job_procs.alive)


@dataclass
class Steps:
    """The commands the update runs, each in a release; tests plant their own. The install is `reinstall`, never `install`: that one asks the deploy guard about origin/main."""
    probe: list = field(default_factory=lambda: ["bash", "scripts/launchd.sh", "probe"])
    #: The three checks reinstall ends on or stops a unit for, read from both releases before anything stops. #2553.
    interactive: list = field(default_factory=lambda: ["uv", "run", "python", "-m", "harness.interactive", "check"])
    lan: list = field(default_factory=lambda: ["bash", "scripts/lan-probe.sh"])
    nodes: list = field(default_factory=lambda: ["uv", "run", "python", "-m", "harness.nodes", "check"])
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


def plan(eval_home: Path, checks: Checks, target: Path | None = None) -> Plan:
    """Every reason the update, or the rollback it may need, would be refused, read without stopping or writing anything.

    With `target` (a release a deploy has built and not yet switched to) it reads what can be known before the switch."""
    from harness import workqueue as wq
    p = Plan(eval_home=eval_home)
    p.home = serving_home(eval_home)
    if p.home is None:
        p.why.append(f"no serving home beside {eval_home}: install one with LH_ROLE=serving scripts/launchd.sh install")
        return p
    p.link = p.home / "deploy"
    p.target, p.previous = (_release(target) if target else _release(eval_home / "deploy")), _release(p.link)
    rec = _record(p.home)
    if (rec and not rec.get("outcome") and rec.get("pid") and rec["pid"] != os.getpid()
            and deploy._is(rec["pid"], rec.get("identity"), rec.get("started"), checks.alive)):
        p.why.append(f"another serving update (pid {rec['pid']}) is running")
    if p.target.parent != eval_home / "releases":
        p.why.append(f"the eval home's deploy link names {p.target}, not a release under {eval_home / 'releases'}")
    elif not _built(p.target):
        p.why.append(f"the eval home's release {p.target.name} is missing or not built")
    unfinished = bool(rec) and rec.get("outcome") in OPEN
    if target is None and unfinished and rec.get("target") == str(p.target) and rec.get("previous"):
        again = Path(rec["previous"])
        p.previous = _release(again) if again.exists() else again
    p.current = target is None and _release(p.link) == p.target and not unfinished
    if p.current or p.why:
        return p
    for refusal in (checks.deploying() if target is None else "", checks.gate(eval_home),
                    checks.env_problem(p.home / "install.env")):
        if refusal:
            p.why.append(refusal)
    found = checks.loops(p.home)
    if found:
        from harness import sweep_guard
        p.why.append("launchd.sh reinstall would refuse: " + "; ".join(sweep_guard.describe(r) for r in found))
    have, want = checks.schema(), wq.code_schema(p.target)
    if target is not None:
        pass
    elif have is None or want is None:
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


def env(eval_home: Path, home: Path, base=None, **extra) -> dict:
    """The environment of the serving home's launchd.sh: its role, home and store, without the sweep override that would stop loops."""
    from harness import sweep_guard
    base = os.environ if base is None else base
    drop = {*deploy_switch.DROP_ENV, sweep_guard.OVERRIDE}
    return {**{k: v for k, v in base.items() if k not in drop}, **deploy_switch.read_install_env(home / deploy_switch.INSTALL_ENV),
            "LH_ROLE": paths.SERVING, paths.ENV_VAR: str(home), paths.EVAL_HOME_ENV: str(eval_home),
            store.BACKEND_ENV: store.backend(), **extra}


def _step(argv: list, cwd: Path, timeout: float, log, environ: dict, knob: str) -> str:
    """'' when argv exited 0 in cwd, else why; a step that outlives `timeout` is killed with everything it started."""
    log.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} in {cwd}: {' '.join(map(str, argv))}\n")
    log.flush()
    name = " ".join(map(str, argv[-2:]))
    try:
        child = subprocess.Popen([str(a) for a in argv], cwd=str(cwd), stdout=log, stderr=subprocess.STDOUT, env=environ,
                                 start_new_session=sys.platform != "win32")
    except OSError as exc:
        return f"{name} could not run: {exc}"
    try:
        with cuts.timeout(knob, f"serving update step {argv[-1]}"):
            rc = child.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        deploy_switch._kill(child)
        return f"{name} timed out after {timeout:.0f} s"
    except BaseException:
        deploy_switch._kill(child)
        raise
    return "" if rc == 0 else f"{name} exited rc {rc}"


def _install(steps: Steps, release: Path, log, environ: dict) -> str:
    return _step(steps.install, release, deploy_switch.INSTALL_TIMEOUT_S, log, environ,
                 "harness/deploy_switch.py:INSTALL_TIMEOUT_S")


def _verify(steps: Steps, release: Path, log, environ: dict, lanes: bool = True) -> str:
    for argv in (steps.audit, *([steps.lanes] if lanes else []), steps.smoke):
        why = _step(argv, release, deploy_switch.VERIFY_TIMEOUT_S, log, {**environ, deploy_switch.SMOKE_PHASE_ENV: "after"},
                    "harness/deploy_switch.py:VERIFY_TIMEOUT_S")
        if why:
            return why
    return ""


def _log(home: Path):
    (home / "logs").mkdir(parents=True, exist_ok=True)
    return open(home / "logs" / "serving-update.log", "a", encoding="utf-8")


def _probes(p: Plan, steps: Steps, log, environ: dict) -> str:
    """'' when launchd.sh probe, the interactive check, the LAN probe and the nodes check pass from the target release and from the one a rollback would reinstall, else why."""
    for where in (p.target, p.previous):
        for argv in (steps.probe, steps.interactive, steps.lan, steps.nodes):
            why = _step(argv, where, deploy.PROBE_TIMEOUT_S, log, environ, "harness/deploy.py:PROBE_TIMEOUT_S")
            if why:
                return f"{where.name}: {why}"
    return ""


def budget() -> float:
    """Seconds the whole update may take at most: its idle wait, every preflight read, a forward and a rollback install and verify, the alert."""
    probes = 2 * 4 * deploy.PROBE_TIMEOUT_S
    return (IDLE_WAIT_S + probes + 2 * deploy_switch.INSTALL_TIMEOUT_S + 5 * deploy_switch.VERIFY_TIMEOUT_S
            + deploy_switch.ALERT_TIMEOUT_S)


def deploy_problem(release: Path, eval_home: Path | str, log, steps: Steps | None = None, checks: Checks | None = None) -> str:
    """What of the serving update's refusals can be read before a deploy of `release` switches (not the gateway, the store schema or a switch in progress), else ''; no serving home is nothing to update. #2553."""
    steps, checks, eval_home = steps or Steps(), checks or Checks(), Path(eval_home)
    if serving_home(eval_home) is None:
        return ""
    p = plan(eval_home, checks, target=release)
    if p.why:
        return "the serving update after this deploy would be refused: " + "; ".join(p.why)
    why = _probes(p, steps, log, env(eval_home, p.home))
    return f"the serving update after this deploy would be refused: {why}" if why else ""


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


def ready(eval_home: Path | str, follow: bool, checks: Checks | None = None, clock=time.monotonic, sleep=time.sleep) -> str:
    """Before a deploy migrates: '' when no serving update runs and, if the deploy follows with one, the lanes are idle; else why it stops. #2553."""
    eval_home = Path(eval_home)
    if serving_home(eval_home) is None:
        return ""
    why = _wait(lambda: "a serving update is running" if running(eval_home) else "", IDLE_WAIT_S, clock, sleep)
    if why:
        return f"{why}; nothing was changed, and the deploy can be queued again"
    if not follow:
        return ""
    checks = checks or Checks()
    why = _wait(lambda: quiet(checks), IDLE_WAIT_S, clock, sleep)
    if why:
        cuts.cut("harness/serving_update.py:IDLE_WAIT_S", "a deploy waiting for idle lanes before it migrates", kept=0, dropped=1)
        return f"not idle after {IDLE_WAIT_S:.0f} s: {why}; nothing was changed, and the deploy can be queued again"
    return ""


def update(eval_home: Path | str | None = None, *, steps: Steps | None = None, checks: Checks | None = None,
           clock=time.monotonic, sleep=time.sleep, say=print) -> dict:
    """Move the serving home to the eval home's release: refusals and idleness first, then flip, reinstall, verify, or back."""
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    if serving_home(eval_home) is None:
        return {"outcome": NONE, "detail": f"no serving home beside {eval_home}: nothing to update"}
    try:
        with exclusive(eval_home):
            return _update(eval_home, steps or Steps(), checks or Checks(), clock, sleep, say)
    except Busy as exc:
        return {"outcome": REFUSED, "detail": str(exc)}


def _stranded(p: Plan, committed: bool, detail: str, steps: Steps, environ: dict) -> dict:
    """A refusal; after a deploy migrated the store it is also recorded and alerted, for the serving home is then behind the store."""
    if not committed:
        return {"outcome": REFUSED, "detail": detail}
    detail = (f"{detail}; the store is already migrated and the serving home still runs {p.previous.name}: fix that and run "
              f"`soh deploy serving-update`")
    with _log(p.home) as log:
        _save(p.home, {"target": str(p.target), "previous": str(p.previous), "stage": "refused", "outcome": REFUSED,
                       "detail": detail, "started": time.time()})
        _alert(steps, p.previous, f"serving update to {p.target.name} refused: {detail}", log, environ)
    return {"outcome": REFUSED, "detail": detail}


def _update(eval_home: Path, steps: Steps, checks: Checks, clock, sleep, say) -> dict:
    committed = bool(os.environ.get(FOR_DEPLOY_ENV))
    p = plan(eval_home, checks)
    if p.why:
        return _stranded(p, committed, "; ".join(p.why), steps, env(eval_home, p.home)) if p.home and p.previous else {
            "outcome": REFUSED, "detail": "; ".join(p.why)}
    if p.current:
        return {"outcome": CURRENT, "detail": f"the serving home already runs {p.target.name}"}
    environ = env(eval_home, p.home)
    waited = _wait(lambda: quiet(checks), IDLE_WAIT_S, clock, sleep, say)
    if waited and not committed:
        cuts.cut("harness/serving_update.py:IDLE_WAIT_S", "the serving update waiting for idle lanes", kept=0, dropped=1)
        return {"outcome": REFUSED, "detail": f"not idle after {IDLE_WAIT_S:.0f} s: {waited}; nothing was stopped"}
    if waited:
        say(f"not idle after {IDLE_WAIT_S:.0f} s ({waited}); the store is migrated, so the serving home updates anyway")
    p = plan(eval_home, checks)
    if p.why or p.current:
        if p.why:
            return _stranded(p, committed, "; ".join(p.why), steps, environ)
        return {"outcome": CURRENT, "detail": "the serving home is current"}
    with _log(p.home) as log:
        log.write(f"=== serving update {p.previous.name} -> {p.target.name} {time.strftime('%Y-%m-%dT%H:%M:%S')} ===\n")
        why = _probes(p, steps, log, environ)
        if why:
            return _stranded(p, committed, f"{why}", steps, environ) if committed else {
                "outcome": REFUSED, "detail": f"{why}; nothing was stopped"}
        rec = {"target": str(p.target), "previous": str(p.previous), "stage": "flipping", "outcome": "", "pid": os.getpid(),
               "identity": proc_identity.identity(os.getpid()),
               "started": time.time()}
        _save(p.home, rec)
        try:
            deploy_switch.flip(p.link, p.target)
            rec["stage"] = "flipped"
            _save(p.home, rec)
            why = _install(steps, p.target, log, environ) or _verify(steps, p.target, log, environ)
        except Exception as exc:  # noqa: BLE001 - anything after the flip ends verified, rolled back, or recorded and alerted
            why = f"{type(exc).__name__}: {exc}"
        except BaseException as exc:
            rec.update(stage=f"interrupted by {type(exc).__name__}")
            _save(p.home, rec)
            _alert(steps, p.previous, f"serving update to {p.target.name} was interrupted ({type(exc).__name__}) after the link "
                                      f"moved; `soh deploy serving-update` finishes or undoes it", log, environ)
            raise
        if not why:
            rec.update(stage="verified", outcome=UPDATED)
            _save(p.home, rec)
            return {"outcome": UPDATED, "detail": f"serving home moved from {p.previous.name} to {p.target.name}"}
        return _back(p, rec, why, steps, log, environ)


def _back(p: Plan, rec: dict, why: str, steps: Steps, log, environ: dict) -> dict:
    """The new release failed `why`: put the previous one back, unless it cannot read the store or there is none to go to, then say so and alert."""
    log.write(f"--- failed: {why}\n")
    if not p.rolls_back:
        rec.update(stage="kept", outcome=KEPT)
        out = {"outcome": KEPT, "detail": f"{why}; {'the previous release ' + p.previous.name + ' cannot read the store' if p.previous != p.target else 'there is no earlier release to go back to'}, so "
                                          f"{p.target.name} keeps the link and its units; read {p.home / 'logs' / 'serving-update.log'}, "
                                          f"fix what failed, and run `soh deploy serving-update` again"}
    else:
        try:
            deploy_switch.flip(p.link, p.previous)
            rec["stage"] = "flipped back"
            _save(p.home, rec)
            bad = _install(steps, p.previous, log, environ) or _verify(steps, p.previous, log, environ, lanes=False)
        except Exception as exc:  # noqa: BLE001 - a rollback that raises is recorded and alerted like one that fails
            bad = f"{type(exc).__name__}: {exc}"
        if bad:
            rec.update(stage="rollback failed", outcome=BROKEN)
            out = {"outcome": BROKEN, "detail": f"{why}; the rollback to {p.previous.name} failed too: {bad}; the serving "
                                                f"home needs the owner"}
        else:
            rec.update(stage="rolled back", outcome=ROLLED_BACK)
            out = {"outcome": ROLLED_BACK, "detail": f"{why}; the serving home is back on {p.previous.name}"}
    _save(p.home, rec)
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
