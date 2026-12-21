"""Update the split serving home to the release the eval home serves, refusing before it stops anything a rollback could not survive (#2553, #2322)."""
from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from harness import atomic_file, cuts, deploy, deploy_switch, paths, store

#: How long the update waits for the gateway and the machine lock to go idle before it refuses with nothing stopped.
IDLE_WAIT_S = 900.0
#: 1 makes a deploy run the update after its switch; 0 leaves the serving home to the owner.
AFTER_DEPLOY = 0
POLL_S = 5.0
RECORD = "serving-update.json"
SUFFIX = "-serving"
CURRENT, UPDATED, REFUSED, ROLLED_BACK, KEPT, BROKEN = "current", "updated", "refused", "rolled back", "kept", "broken"
OK = (CURRENT, UPDATED)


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
    """The release the serving home's deploy link names, running or not, for prune to keep. #2553."""
    home = serving_home(eval_home)
    return {_release(home / "deploy")} if home else set()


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
    return f"deploy {got['id']} is switching the eval home" if got and got["running"] else ""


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
    if rec and not rec.get("outcome") and rec.get("pid") and rec["pid"] != os.getpid() and checks.alive(int(rec["pid"])):
        p.why.append(f"another serving update (pid {rec['pid']}) is running")
    if p.target.parent != eval_home / "releases":
        p.why.append(f"the eval home's deploy link names {p.target}, not a release under {eval_home / 'releases'}")
    elif not _built(p.target):
        p.why.append(f"the eval home's release {p.target.name} is missing or not built")
    p.current = target is None and p.previous == p.target and not (rec and rec.get("outcome") in ("", KEPT, BROKEN))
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
        p.rolls_back = speaks is not None and have is not None and speaks >= have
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
    return {**{k: v for k, v in base.items() if k not in drop}, "LH_ROLE": paths.SERVING, paths.ENV_VAR: str(home),
            paths.EVAL_HOME_ENV: str(eval_home), store.BACKEND_ENV: store.backend(), **extra}


def _step(argv: list, cwd: Path, timeout: float, log, environ: dict, knob: str) -> str:
    """'' when argv exited 0 in cwd, else why."""
    log.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} in {cwd}: {' '.join(map(str, argv))}\n")
    log.flush()
    name = " ".join(map(str, argv[-2:]))
    try:
        with cuts.timeout(knob, f"serving update step {argv[-1]}"):
            got = subprocess.run([str(a) for a in argv], cwd=str(cwd), stdout=log, stderr=subprocess.STDOUT, env=environ,
                                 timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"{name} timed out after {timeout:.0f} s"
    except OSError as exc:
        return f"{name} could not run: {exc}"
    return "" if got.returncode == 0 else f"{name} exited rc {got.returncode}"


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
    """'' when launchd.sh probe passes from the target release and from the one a rollback would reinstall, else why."""
    for where in (p.target, p.previous):
        why = _step(steps.probe, where, deploy.PROBE_TIMEOUT_S, log, environ, "harness/deploy.py:PROBE_TIMEOUT_S")
        if why:
            return f"launchd probe from {where.name}: {why}"
    return ""


def deploy_problem(release: Path, eval_home: Path | str, log, steps: Steps | None = None, checks: Checks | None = None) -> str:
    """Why the serving update that follows a deploy of `release` would be refused, read before the deploy switches; '' when none. #2553."""
    steps, checks, eval_home = steps or Steps(), checks or Checks(), Path(eval_home)
    p = plan(eval_home, checks, target=release)
    if p.why:
        return "the serving update after this deploy would be refused: " + "; ".join(p.why)
    why = _probes(p, steps, log, env(eval_home, p.home))
    return f"the serving update after this deploy would be refused: {why}" if why else ""


def update(eval_home: Path | str | None = None, *, steps: Steps | None = None, checks: Checks | None = None,
           clock=time.monotonic, sleep=time.sleep, say=print) -> dict:
    """Move the serving home to the eval home's release: refusals and idleness first, then flip, reinstall, verify, or back."""
    steps, checks = steps or Steps(), checks or Checks()
    eval_home = Path(eval_home) if eval_home else paths.store_owner()
    p = plan(eval_home, checks)
    if p.why:
        return {"outcome": REFUSED, "detail": "; ".join(p.why)}
    if p.current:
        return {"outcome": CURRENT, "detail": f"the serving home already runs {p.target.name}"}
    end, waited = clock() + IDLE_WAIT_S, ""
    while True:
        waited = quiet(checks)
        if not waited:
            break
        if clock() >= end:
            cuts.cut("harness/serving_update.py:IDLE_WAIT_S", "the serving update waiting for idle lanes", kept=0, dropped=1)
            return {"outcome": REFUSED, "detail": f"not idle after {IDLE_WAIT_S:.0f} s: {waited}; nothing was stopped"}
        say(f"waiting for idle lanes: {waited}")
        sleep(POLL_S)
    p = plan(eval_home, checks)
    if p.why or p.current:
        return {"outcome": REFUSED if p.why else CURRENT, "detail": "; ".join(p.why) or "the serving home is current"}
    environ = env(eval_home, p.home)
    with _log(p.home) as log:
        log.write(f"=== serving update {p.previous.name} -> {p.target.name} {time.strftime('%Y-%m-%dT%H:%M:%S')} ===\n")
        why = _probes(p, steps, log, environ)
        if why:
            return {"outcome": REFUSED, "detail": f"{why}; nothing was stopped"}
        rec = {"target": str(p.target), "previous": str(p.previous), "stage": "flipping", "outcome": "", "pid": os.getpid(),
               "started": time.time()}
        _save(p.home, rec)
        deploy_switch.flip(p.link, p.target)
        rec["stage"] = "flipped"
        _save(p.home, rec)
        why = _install(steps, p.target, log, environ) or _verify(steps, p.target, log, environ)
        if not why:
            rec.update(stage="verified", outcome=UPDATED)
            _save(p.home, rec)
            return {"outcome": UPDATED, "detail": f"serving home moved from {p.previous.name} to {p.target.name}"}
        return _back(p, rec, why, steps, log, environ)


def _back(p: Plan, rec: dict, why: str, steps: Steps, log, environ: dict) -> dict:
    """The new release failed `why`: put the previous one back, unless it cannot read the store, then say so and alert."""
    log.write(f"--- failed: {why}\n")
    if not p.rolls_back:
        rec.update(stage="kept", outcome=KEPT)
        out = {"outcome": KEPT, "detail": f"{why}; the previous release {p.previous.name} cannot read the store, so "
                                          f"{p.target.name} keeps the link and its units; read {p.home / 'logs' / 'serving-update.log'}, "
                                          f"fix what failed, and run `soh deploy serving-update` again"}
    else:
        deploy_switch.flip(p.link, p.previous)
        rec["stage"] = "flipped back"
        _save(p.home, rec)
        bad = _install(steps, p.previous, log, environ) or _verify(steps, p.previous, log, environ, lanes=False)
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
