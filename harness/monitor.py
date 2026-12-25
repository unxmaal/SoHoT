"""Machine monitoring through monit (#1485): render its config, install it, act on its alerts, read its state."""
from __future__ import annotations

import json
import math
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from harness import alert_policy, atomic_file
from harness import paths

#: Free GiB on the system Data volume below which monit alerts.
DISK_ALERT_GIB = 50
#: Free GiB at which the queue and the running evals pause, then monit alerts.
DISK_PAUSE_GIB = 25
#: Free GiB above DISK_PAUSE_GIB the Data volume must reach before a disk pause lifts itself. #2066, #2494.
DISK_RESUME_GIB = 8
#: Free GiB under which a disk pause refuses a client's image or video job, which writes a few MB, instead of running it. #2494.
DISK_CLIENT_FLOOR_GIB = 5
#: Seconds between monit's checks.
CYCLE_S = 300
#: Seconds memory pressure stays at warn or worse before monit alerts.
MEMORY_WARN_S = 600
#: Seconds memory pressure stays normal before monit ends its episode with one recovered alert. #1870.
MEMORY_CALM_S = 3600
#: Seconds the Needs-you pass may take to gather the status page's sections and alert on what began or cleared. #2134.
NEEDS_YOU_TIMEOUT_S = 120
#: Cycles in a row the Needs-you pass must fail before monit alerts that it cannot read the status. #2134.
NEEDS_YOU_FAILS = 3
#: Seconds a service port stays closed before monit alerts; launchd restarts it meanwhile.
SERVICE_DOWN_S = 600
#: Local hour in which monit asks each cycle whether the store's daily dump is due; the first ask makes it. #1591.
STORE_BACKUP_HOUR = 2
#: Seconds the du of the known growers may take on a disk alert, all of them together.
DU_TIMEOUT_S = 30
#: Seconds the webhook post may take.
POST_TIMEOUT_S = 10
#: Seconds a local command (monit -t, monit summary, launchctl, the notifier) may take.
CLI_TIMEOUT_S = 30
#: Seconds install waits for the old monit to leave launchd after bootout before it refuses to bootstrap. #1521.
UNLOAD_WAIT_S = 30.0
#: Seconds install waits for launchd to list a pid for the monit it bootstrapped.
START_WAIT_S = 10.0
#: Bootstraps install tries before it says monit is not loaded.
BOOTSTRAP_TRIES = 2
#: Seconds between launchctl polls.
POLL_S = 0.2
#: Discord refuses a message longer than this.
POST_CHARS = 2000

ENV_FILE = "monitor.env"
WEBHOOK = "SOH_ALERT_WEBHOOK"
UNIT = "monit"
#: monit 6.0.0 sends kill(-1, SIGKILL) when a fork or pipe fails; this dylib, loaded into monit, refuses it. #2072.
GUARD_SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "monit-guard.c"
GUARD_PROBE = "MONIT_GUARD_PROBE"
TITLE = "SoHoT monit"
RECOVERED = "recovered"
DISK_HELD = "disk-held"
DISK_KINDS = ("disk", "disk-pause", DISK_HELD)
KINDS = DISK_KINDS + ("volume", "volume-low", "memory", "service", "deploy", "store", "store-backup", "gpu-refused",
                           "queue-stale", "gateway-degraded", "needs-you", "readings-disagree", RECOVERED)
#: (monit name, launchd unit, port variable, the launcher's default port): read as scripts/serve-*.sh read them.
SERVICES = (("gateway", "gateway", "GATEWAY_PORT", 4000), ("mlx", "mlx", "MLX_PORT", 8081),
            ("tts", "tts", "TTS_PORT", 8890))
#: Services monit watches only while speech is on.
SPEECH = ("tts",)
HEADER = "# Rendered by `soh monitor install` (#1485). Install again rather than editing it."
_UNQUOTABLE = re.compile(r'[\s"]')


def state_dir(home: Path | None = None) -> Path:
    return Path(home or paths.home()) / "monit"


def rc_path(home: Path | None = None) -> Path:
    return state_dir(home) / "monitrc"


def alerts_path(home: Path | None = None) -> Path:
    return state_dir(home) / "alerts.jsonl"


def env_path(home: Path | None = None) -> Path:
    return Path(home or paths.home()) / ENV_FILE


def plist_path() -> Path:
    from harness import volume
    return volume.agents_dir() / f"{label()}.plist"


def cycles(seconds: float) -> int:
    return math.ceil(seconds / CYCLE_S) or 1


def read_env(path: Path) -> dict:
    """KEY=VALUE lines of the owner's monitor.env; a missing file is empty."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        out[key.strip()] = value.strip().strip("'\"")
    return out


def mount_point(path: str, run=None) -> str:
    """The mount point of the filesystem holding `path` (or its nearest existing parent), as df names it."""
    if run is None:
        run = subprocess.run
    where = Path(os.path.abspath(path))
    while not where.exists() and where != where.parent:
        where = where.parent
    try:
        got = run(["df", "-P", str(where)], capture_output=True, text=True, timeout=CLI_TIMEOUT_S)
        fields = got.stdout.strip().splitlines()[-1].split(None, 5) if got.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, IndexError):
        fields = []
    if len(fields) == 6 and fields[5].startswith("/"):
        return fields[5]
    from harness import volume
    return volume.volume_of(str(path))


def models_volume(data: str, run=None) -> str | None:
    """The weights root's volume when it is not the system Data volume, mounted or not."""
    if run is None:
        run = subprocess.run
    from harness import env, volume
    vol = volume.volume_of(env.configured())
    if Path(vol) == Path(vol).parent:
        return None
    if Path(vol).exists() and mount_point(vol, run=run) == data:
        return None
    return vol


def job_path(which=None) -> str:
    """PATH for monit's actions: uv, monit, the notifier and docker wherever they are installed, then the system's."""
    if which is None:
        which = shutil.which
    dirs = [os.path.dirname(p) for p in (which("uv"), which("monit"), which("terminal-notifier"), which("docker"))
            if p]
    dirs += ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    return ":".join(dict.fromkeys(dirs))


def scripts_dir() -> Path:
    """The deploy checkout's scripts when it has this monitor's, else this checkout's."""
    deploy = paths.deploy_checkout()
    if deploy is not None and all((deploy / "scripts" / s.name).is_file()
                                  for s in (paths.REPO / "scripts").glob("monit-*.sh")):
        return deploy / "scripts"
    return paths.REPO / "scripts"


def watched_services(agents: Path | None = None) -> list[tuple[str, int]]:
    """(name, port) of every service whose launchd unit is installed; tts only while speech is on (#2068)."""
    from harness import audio, volume
    where = agents or volume.agents_dir()
    return [(name, int(os.environ.get(var) or port)) for name, unit, var, port in SERVICES
            if (where / f"{volume.prefix()}.{unit}.plist").is_file() and (name not in SPEECH or audio.speech_enabled())]


def spec_here(run=None) -> dict:
    """What this machine's config is rendered from."""
    if run is None:
        run = subprocess.run
    from harness import fetching, store_service
    home = paths.home()
    data = mount_point(str(home), run=run)
    return {"home": str(home), "scripts": str(scripts_dir()), "path": job_path(), "data": data,
            "models": models_volume(data, run=run), "models_floor_gib": fetching.disk_floor() // (1024 ** 3),
            "services": watched_services(), "store": store_service.hosted_here(home)}


def _word(value) -> str:
    text = str(value)
    if not text or _UNQUOTABLE.search(text):
        raise ValueError(f"monit cannot take {text!r} in an exec line: it has a space or a quote")
    return text


def render(s: dict) -> str:
    """The monitrc text for a spec from spec_here(). It holds no secret: the webhook is read when an alert fires."""
    home, st = _word(s["home"]), _word(f"{s['home']}/monit")
    prefix = f"/usr/bin/env PATH={_word(s['path'])} {paths.ENV_VAR}={home}"
    alert = f"{prefix} {_word(s['scripts'])}/monit-alert.sh"

    def then(kind: str, recover: bool = True, calm: int = 1, repeat: int = 0) -> str:
        after = f" for {calm} cycles" if calm > 1 else ""
        back = f' else if succeeded{after} then exec "{alert} {RECOVERED}"' if recover else ""
        again = f" repeat every {repeat} cycles" if repeat else ""
        return f'then exec "{alert} {kind}"{again}{back}'

    out = [HEADER, f"set daemon {CYCLE_S}", f"set log {home}/logs/monit.log", f"set pidfile {st}/monit.pid",
           f"set idfile {st}/monit.id", f"set statefile {st}/monit.state",
           f"set httpd unixsocket {st}/monit.sock", "    allow localhost", "",
           f'check program system_data with path "{prefix} {s["scripts"]}/monit-disk.sh {_word(s["data"])} '
           f'{DISK_ALERT_GIB} {DISK_PAUSE_GIB}" with timeout {CLI_TIMEOUT_S} seconds',
           f"    if status != 0 {then('disk')}",
           f"    if status = 2 {then('disk-pause', recover=False)}", ""]
    if s.get("models"):
        out += [f"check filesystem models_volume with path {_word(s['models'])}",
                f"    if does not exist {then('volume')}",
                f"    if space free < {int(s['models_floor_gib'])} GB {then('volume-low')}", ""]
    out += [f'check program memory_pressure with path "{prefix} {s["scripts"]}/monit-pressure.sh" '
            f"with timeout {CLI_TIMEOUT_S} seconds",
            f"    if status != 0 for {cycles(MEMORY_WARN_S)} cycles "
            f"{then('memory', calm=cycles(MEMORY_CALM_S))}", ""]
    from harness import contention
    out += [f'check program queue_moves with path "{prefix} {s["scripts"]}/monit-queue.sh" '
            f"with timeout {CLI_TIMEOUT_S} seconds",
            f"    if status != 0 {then('queue-stale', repeat=cycles(contention.PAUSE_REALERT_S))}", ""]
    out += [f'check program needs_you_pass with path "{prefix} {s["scripts"]}/monit-needs-you.sh" '
            f"with timeout {NEEDS_YOU_TIMEOUT_S} seconds",
            f"    if status != 0 for {NEEDS_YOU_FAILS} cycles {then('needs-you')}", ""]
    out += [f'check program status_page with path "{prefix} {s["scripts"]}/monit-status.sh" '
            f"with timeout {CLI_TIMEOUT_S} seconds",
            f"    if status != 0 for {cycles(SERVICE_DOWN_S)} cycles {then('service')}", ""]
    out += [f'check program mcp_server with path "{prefix} {s["scripts"]}/monit-mcp.sh" '
            f"with timeout {CLI_TIMEOUT_S} seconds",
            f"    if status != 0 for {cycles(SERVICE_DOWN_S)} cycles {then('service')}", ""]
    for name, port in s.get("services") or []:
        out += [f"check host service_{_word(name)} with address 127.0.0.1",
                f"    if failed port {int(port)} type tcp for {cycles(SERVICE_DOWN_S)} cycles {then('service')}", ""]
    if any(name == "gateway" for name, _ in s.get("services") or []):
        out += [f'check program gateway_served with path "{prefix} {s["scripts"]}/monit-gateway.sh" '
                f"with timeout {CLI_TIMEOUT_S} seconds",
                f"    if status != 0 {then('gateway-degraded')}", ""]
    if s.get("store"):
        from harness import store_service
        store = f"{prefix} {s['scripts']}/monit-store.sh"
        out += [f'check program store_postgres with path "{store} check" with timeout {CLI_TIMEOUT_S} seconds',
                f"    if status != 0 for {cycles(SERVICE_DOWN_S)} cycles {then('store')}", "",
                f'check program store_backup with path "{store} backup" '
                f"with timeout {store_service.DUMP_TIMEOUT_S} seconds",
                f'    every "* {int(STORE_BACKUP_HOUR)} * * *"',
                f"    if status != 0 {then('store-backup')}", ""]
    return "\n".join(out)


def guard_path(home: Path | None = None) -> Path:
    return rc_path(home).parent / "monit-guard.dylib"


def guarded(argv: list[str], lib: Path, **env: str) -> list[str]:
    """argv run with the guard dylib loaded into it, through /usr/bin/env so launchd passes it on."""
    return ["/usr/bin/env", f"DYLD_INSERT_LIBRARIES={lib}", *(f"{k}={v}" for k, v in env.items()), *argv]


def guard(monit: str, home: Path | None = None, run=None) -> Path:
    """Build the guard into the home and prove dyld loads it into this monit; InstallError otherwise."""
    if run is None:
        run = subprocess.run
    lib = guard_path(home)
    lib.parent.mkdir(parents=True, exist_ok=True)
    new, probe = lib.with_name(lib.name + ".new"), lib.with_name(lib.name + ".probe")
    got = run(["cc", "-dynamiclib", "-O2", "-o", str(new), str(GUARD_SOURCE)], capture_output=True, text=True,
              timeout=CLI_TIMEOUT_S * 4)
    if got.returncode != 0:
        raise InstallError(f"cc could not build {lib}, so monit stays unloaded: {(got.stderr or got.stdout)[-300:]}")
    probe.unlink(missing_ok=True)
    run(guarded([monit, "-V"], new, **{GUARD_PROBE: str(probe)}), capture_output=True, text=True,
        timeout=CLI_TIMEOUT_S)
    if not probe.is_file():
        new.unlink(missing_ok=True)
        raise InstallError(f"dyld did not load {new.name} into {monit}, so its kill(-1) would not be refused; "
                           "monit stays unloaded")
    probe.unlink()
    atomic_file.replace(new, lib)
    return lib


def label() -> str:
    """monit's launchd label in this home: the serving home's names the serving prefix. #2418."""
    from harness import volume
    return f"{volume.prefix()}.{UNIT}"


def plist(monit: str, home: Path) -> bytes:
    log = str(Path(home) / "logs" / "monit.log")
    argv = guarded([monit, "-I", "-c", str(rc_path(home))], guard_path(home))
    return plistlib.dumps({"Label": label(), "ProgramArguments": argv,
                           "RunAtLoad": True, "KeepAlive": True, "StandardOutPath": log, "StandardErrorPath": log,
                           "ProcessType": "Background"})


class InstallError(RuntimeError):
    pass


def write_rc(text: str, home: Path | None = None) -> Path:
    """The config at mode 600: monit refuses a control file others can read."""
    rc = rc_path(home)
    rc.parent.mkdir(parents=True, exist_ok=True)
    (Path(home or paths.home()) / "logs").mkdir(parents=True, exist_ok=True)
    tmp = rc.with_suffix(".new")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o600)
    atomic_file.replace(tmp, rc)
    return rc


def syntax(monit: str, rc: Path, run=None) -> str:
    """'' when `monit -t` accepts the config, else what it said."""
    if run is None:
        run = subprocess.run
    got = run([monit, "-t", "-c", str(rc)], capture_output=True, text=True, timeout=CLI_TIMEOUT_S)
    return "" if got.returncode == 0 else (got.stdout + got.stderr).strip()[-600:]


def install(run=None, which=None, platform: str | None = None, sleep=time.sleep) -> dict:
    """Render this machine's config, check it, and load monit under launchd. The webhook is never written."""
    if run is None:
        run = subprocess.run
    if which is None:
        which = shutil.which
    if (platform or sys.platform) != "darwin":
        raise InstallError("soh monitor install is macOS-only: it loads a launchd agent")
    if not live_home():
        raise InstallError(off_live(f"soh monitor install (launchctl bootout and bootstrap of {label()})"))
    monit = which("monit")
    if not monit:
        raise InstallError("monit is not installed: brew install monit")
    from harness import volume
    s = spec_here(run=run)
    text = render(s)
    try:
        same = rc_path().read_text(encoding="utf-8") == text
    except OSError:
        same = False
    rc = write_rc(text)
    said = syntax(monit, rc, run=run)
    if said:
        raise InstallError(f"monit -t refused {rc}: {said}")
    guard(monit, run=run)
    unit = plist_path()
    unit.parent.mkdir(parents=True, exist_ok=True)
    body = plist(monit, paths.home())
    def quiet(argv, **kw):
        return run(argv, capture_output=True, text=True, timeout=CLI_TIMEOUT_S)

    target = f"{volume._domain()}/{label()}"
    out = {"rc": str(rc), "plist": str(unit), "spec": s, "webhook": webhook_set(), "unchanged": False}
    # A deploy runs this every install; a monit already on this config and plist is left running. #1521.
    if same and unit.is_file() and unit.read_bytes() == body and running_pid(quiet, target):
        return {**out, "unchanged": True, "pid": running_pid(quiet, target)}
    unit.write_bytes(body)
    ops, said = volume.Ops(run=quiet, sleep=sleep), ""
    for attempt in range(1, BOOTSTRAP_TRIES + 1):
        quiet(["launchctl", "bootout", target])
        # Bootstrapping into a teardown launchd has not finished loses the new job with the old one. #1518, #1521.
        if not volume._await_unload(label(), ops, tries=math.ceil(UNLOAD_WAIT_S / POLL_S)):
            raise InstallError(f"monit is NOT loaded: {target} was still listed {UNLOAD_WAIT_S:.0f} s after bootout, "
                               "so nothing was bootstrapped; see launchctl print " + target)
        got = quiet(["launchctl", "bootstrap", volume._domain(), str(unit)])
        if got.returncode != 0:
            said = f"launchctl bootstrap {unit} failed: {(got.stderr or got.stdout).strip()[:300]}"
            continue
        for _ in range(math.ceil(START_WAIT_S / POLL_S)):
            pid = running_pid(quiet, target)
            if pid:
                return {**out, "pid": pid, "attempts": attempt}
            sleep(POLL_S)
        said = f"launchd shows no running monit {START_WAIT_S:.0f} s after bootstrap"
    raise InstallError(f"monit is NOT loaded after {BOOTSTRAP_TRIES} bootstraps ({said}): nothing watches the disk, "
                       "memory pressure or the models volume until soh monitor install succeeds")


def running_pid(quiet, target: str) -> int | None:
    """The pid launchd lists for a loaded, running label; None when it is unloaded or not running."""
    got = quiet(["launchctl", "print", target])
    m = re.search(r"^\tpid = (\d+)", got.stdout or "", re.M) if got.returncode == 0 else None
    return int(m.group(1)) if m else None


def webhook_set(home: Path | None = None) -> bool:
    return bool(read_env(env_path(home)).get(WEBHOOK))


def env_mode_problem(home: Path | None = None) -> str:
    p = env_path(home)
    try:
        mode = p.stat().st_mode
    except OSError:
        return ""
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        return f"{p} is mode {stat.S_IMODE(mode):o}; it holds the webhook, make it 600"
    return ""


def summary(monit: str, rc: Path, run=None) -> tuple[bool, list[str]]:
    """(running, monit summary lines) from the daemon through its socket."""
    if run is None:
        run = subprocess.run
    try:
        got = run([monit, "-c", str(rc), "summary"], capture_output=True, text=True, timeout=CLI_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, [f"monit summary failed: {exc}"]
    lines = [ln.rstrip() for ln in (got.stdout or got.stderr).splitlines() if ln.strip()]
    return got.returncode == 0, lines


def _refused() -> str:
    """The standing gpu refusal of a store outage as a problem line, '' when none stands. #1648."""
    from harness import exclusive
    got = exclusive.refusal()
    if not got:
        return ""
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(got.get("at") or 0)))
    return f"gpu work refused since {when}: {got.get('reason') or 'the store is unreachable'}"


def status(run=None, which=None, expected: str | None = None) -> dict:
    """Is monit installed, running and on the config install would write now; is the webhook set."""
    if run is None:
        run = subprocess.run
    if which is None:
        which = shutil.which
    monit, rc = which("monit"), rc_path()
    out = {"installed": bool(monit), "rc": str(rc), "current": None, "running": False, "summary": [],
           "webhook": webhook_set(), "problems": []}
    probs = out["problems"]
    refused = _refused()
    if refused:
        probs.append(refused)
    if not monit:
        probs.append("monit is not installed (brew install monit, then soh monitor install): nothing watches "
                     "the disk, memory pressure or the models volume")
        return out
    if not rc.is_file():
        probs.append("monit is installed but not configured: run soh monitor install")
    else:
        if expected is None:
            try:
                expected = render(spec_here(run=run))
            except ValueError as exc:
                expected = f"unrenderable: {exc}"
        out["current"] = rc.read_text(encoding="utf-8") == expected
        if not out["current"]:
            probs.append(f"{rc} is not what soh monitor install renders now: run soh monitor install")
        out["running"], out["summary"] = summary(monit, rc, run=run)
        if not out["running"]:
            probs.append("monit is not running: soh monitor install loads it")
        else:
            seen = {ln.split()[0] for ln in out["summary"] if ln.split()}
            lost = [n for n in re.findall(r"^check \S+ (\S+)", rc.read_text(encoding="utf-8"), re.M) if n not in seen]
            if lost:
                probs.append(f"monit is running an older config (its summary has no {', '.join(lost)}): "
                             "soh monitor install reloads it")
    if not out["webhook"]:
        probs.append(f"no {WEBHOOK} in {env_path()}: alerts go to the desktop and the morning brief only")
    mode = env_mode_problem()
    if mode:
        probs.append(mode)
    return out


def desktop(title: str, message: str, run=None, which=None, platform: str | None = None) -> str:
    """terminal-notifier when installed; the watchdog's osascript notice when it is absent or fails."""
    if run is None:
        run = subprocess.run
    if which is None:
        which = shutil.which
    from harness import watchdog, watchdog_hands
    platform = platform or sys.platform
    tn = which("terminal-notifier") if platform == "darwin" else None
    if not tn:
        return watchdog_hands.desktop(title, message, run=run, platform=platform)
    try:
        got = run([tn, "-title", title, "-message", message[:200], "-group", label()], capture_output=True, text=True,
                  timeout=CLI_TIMEOUT_S)
        if got.returncode == 0:
            return "notified"
        first = f"terminal-notifier rc {got.returncode}"
    except (OSError, subprocess.SubprocessError) as exc:
        first = f"terminal-notifier {type(exc).__name__}"
    second = watchdog_hands.desktop(title, message, run=run, platform=platform)
    if second.startswith(watchdog.NOTIFIED):
        return f"notified by osascript after {first}"
    return f"notify failed: {first}; {second.removeprefix('notify failed: ')}"


def post(text: str, url: str, opener=None) -> str:
    """POST {"content": text} to the webhook; the outcome never holds the URL."""
    opener = opener or urllib.request.urlopen
    body = json.dumps({"content": text[:POST_CHARS]}).encode()
    try:
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "SoHoT-monit (#1485)"})
        with opener(req, timeout=POST_TIMEOUT_S) as resp:
            return f"posted: HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return f"post failed: HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001 - any failure is reported without its message, which may name the URL
        return f"post failed: {type(exc).__name__}"


def growers(home: Path | None = None) -> list[tuple[str, Path]]:
    """What has filled the Data volume before: runs, the repo lane's worktrees and mirrors, the queue, runtime trials."""
    from evals import repo
    from harness import nimble_models, runtime_trials
    home = Path(home or paths.home())
    cache = repo.cache_root()
    checkout = Path(paths.REPO)
    agents = [*sorted(checkout.parent.glob(f"{checkout.name}-*")), checkout / ".claude" / "worktrees"]
    return [("runs", home / "runs"), ("repo worktrees", cache / "work"), ("repo cache", cache),
            ("queue", home / "queue"), ("runtime trials", home / runtime_trials.TRIALS_DIR),
            ("nimble models", nimble_models.roots()), ("test postgres", home / "test-pg"),
            ("uv cache", Path.home() / ".cache" / "uv"), ("repo tmp", checkout / "tmp"),
            ("agent worktrees", [p for p in agents if p.is_dir()])]


def du(found: list[tuple[str, Path]], timeout: float, popen=None,
       clock=time.monotonic, sleep=time.sleep) -> list[dict]:
    """KiB under each grower by du -skc (the last line is the total), all at once and stopped at `timeout`; a du cut short says so."""
    popen = popen or subprocess.Popen
    procs = []
    for name, path in found:
        dirs = [Path(p) for p in (path if isinstance(path, list) else [path]) if Path(p).is_dir()]
        if not dirs:
            procs.append((name, path, None))
            continue
        procs.append((name, path, popen(["du", "-skc", *map(str, dirs)], stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True)))
    deadline, out = clock() + timeout, []
    while clock() < deadline and any(p is not None and p.poll() is None for _, _, p in procs):
        sleep(0.05)
    for name, path, proc in procs:
        row = {"name": name, "path": " ".join(map(str, path)) if isinstance(path, list) else str(path),
               "kib": None, "why": "absent"}
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.communicate()
            row["why"] = f"over {timeout:g}s, not measured"
            from harness import cuts
            cuts.cut("harness/monitor.py:DU_TIMEOUT_S", f"du of {name} on a disk alert", value=timeout)
        elif proc is not None:
            fields = ((proc.communicate()[0] or "").strip().splitlines() or [""])[-1].split()
            row.update(kib=int(fields[0]), why="") if fields and fields[0].isdigit() else row.update(why="no answer")
        out.append(row)
    return out


def du_line(rows: list[dict]) -> str:
    def one(r):
        return f"{r['name']} {r['kib'] / 1024 ** 2:.1f} GiB" if r["kib"] is not None else f"{r['name']} {r['why']}"
    return "growers: " + ", ".join(one(r) for r in sorted(rows, key=lambda r: -(r["kib"] or 0)))


def pause_all(reason: str) -> dict:
    """Pause the job queue and every running eval through its pause file, the watchdog's request path."""
    from harness import queue_pause, watchdog_observe
    queue_pause.pause(reason, disk=str(paths.home()))
    reader = watchdog_observe.ProgressFiles()
    return {"queue": "paused", "runs": [reader.pause(r, reason) for r in reader.runs()]}


def record(entry: dict, home: Path | None = None) -> None:
    p = alerts_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")


def _scrub(text: str, secret: str) -> str:
    return text.replace(secret, "<webhook>") if secret else text


def live_home(home: Path | None = None) -> bool:
    """Is `home` the machine's live home, the one whose alerts reach the owner. #1720."""
    return Path(home or paths.home()).resolve() == Path(paths.DEFAULT_HOME).resolve()


def off_live(what: str, home: Path | None = None) -> str:
    """Why `what`, an act on the whole machine, is refused from a home live_home() says is not the live one. #1963."""
    return (f"refused: {Path(home or paths.home())} is not the live home {paths.DEFAULT_HOME}, and {what} acts on "
            "the whole machine; run it from the live home")


def alert(kind: str, environ=None, *, notify=None, send=None, pause=None, measure=None, clock=time.time,
          home: Path | None = None) -> dict:
    """monit's exec action: pause first on disk-pause, then the alert line, the desktop and the webhook; du on disk."""
    pause = pause or pause_all
    if kind not in KINDS:
        raise ValueError(f"unknown alert kind {kind!r}; one of {', '.join(KINDS)}")
    environ = os.environ if environ is None else environ
    if live_home(home):
        notify, send = notify or desktop, send or post
    else:
        quiet = f"not sent: {Path(home or paths.home())} is not the live home {paths.DEFAULT_HOME}"
        notify, send = (lambda *a: quiet), (lambda *a: quiet)
    url = read_env(env_path(home)).get(WEBHOOK, "")
    service, event, desc = (_scrub(environ.get(k) or d, url) for k, d in
                            (("MONIT_SERVICE", "manual"), ("MONIT_EVENT", ""), ("MONIT_DESCRIPTION", "")))
    entry = {"at": clock(), "kind": kind, "service": service, "event": event, "description": desc}
    if kind == "disk-pause":
        entry["paused"] = pause(f"monit: {service} {desc}")
    message = f"{kind}: {service}: {desc}".strip()
    if kind == RECOVERED:
        opened = open_failure(service, home)
        if opened is None:
            entry["held"] = f"not sent: no {service} alert is open, so its failure never paged"
            notify, send = (lambda *a: entry["held"]), (lambda *a: entry["held"])
        else:
            message += _lasted(entry, opened)
    if kind == "disk-pause":
        n = len(entry["paused"].get("runs") or [])
        message += (f"; paused the job queue and {n} running eval(s); it lifts itself at "
                    f"{DISK_PAUSE_GIB + DISK_RESUME_GIB} GiB free, and a deploy still runs")
    entry["message"] = message
    entry["desktop"] = notify(TITLE, entry["message"])
    with alert_policy.locked(home):
        state, text = alert_policy.load(home), ""
        if kind == RECOVERED:
            text = alert_policy.end(state, service, entry["at"]) if "held" not in entry else ""
            entry["policy"] = "recovery posted" if text else entry.get("held") or "its start never reached Discord"
        else:
            entry["policy"] = alert_policy.begin(state, entry, _since(kind, environ, entry["at"]))
        alert_policy.save(state, home)
    entry["webhook"] = publish(text, home, send=send, clock=clock)["webhook"] if text else entry["policy"]
    record(entry, home)
    _bound(kind, f"monit {service}: {desc}")
    if kind in DISK_KINDS:
        rows = (measure or (lambda: du(growers(home), DU_TIMEOUT_S)))()
        line = du_line(rows)
        after = {"at": clock(), "kind": "du", "service": service, "event": "", "description": line, "rows": rows,
                 "webhook": "held: the line joins the disk outage's post"}
        record(after, home)
        entry["du"] = line
        with alert_policy.locked(home):
            later = alert_policy.load(home)
            if service in later[alert_policy.OPEN]:
                o = later[alert_policy.OPEN][service]
                o["text"] = f"{o['text']}; {line}"[:alert_policy.TEXT_CHARS * 2]
                alert_policy.save(later, home)
    return entry


def _since(kind: str, environ, at: float) -> float:
    """When the fault began: MONIT_SINCE when the caller knows, else `at` less the cycles monit waited before alerting."""
    try:
        known = float(environ.get("MONIT_SINCE") or 0)
    except ValueError:
        known = 0.0
    return known or at - (cycles(SERVICE_DOWN_S) - 1) * CYCLE_S * (kind in ("service", "store"))


def publish(text: str, home: Path | None = None, send=None, clock=time.time) -> dict:
    """One post the alert policy decided on: to the webhook of the live home, and a line in the policy's own log."""
    url = read_env(env_path(home)).get(WEBHOOK, "")
    if not live_home(home):
        result = f"not sent: {Path(home or paths.home())} is not the live home {paths.DEFAULT_HOME}"
    else:
        result = _scrub((send or post)(f"{TITLE}: {text}", url), url) if url else "no webhook set"
    row = {"at": clock(), "text": _scrub(text, url), "webhook": result}
    log = state_dir(home) / alert_policy.POSTS
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")
    return row


def govern(open_alerts: list[dict], now: float, *, complete: bool = True, home: Path | None = None, send=None) -> list[dict]:
    """The Discord posts due at `now` for the alerts open in the log: starts held long enough, reminders, recoveries, the digest."""
    with alert_policy.locked(home):
        state = alert_policy.load(home)
        held = [o for o in state[alert_policy.OPEN].values() if not o.get("posted")]
        texts = alert_policy.tick(state, open_alerts, now, complete=complete)
        if held:
            from harness import cuts
            cuts.cut("harness/alert_policy.py:HOLD_S", f"{len(held)} outage(s) held back from Discord until they last "
                     f"{alert_policy.HOLD_S:g} s", kept=len(texts), dropped=len(held))
        alert_policy.save(state, home)
    return [publish(t, home, send=send, clock=lambda: now) for t in texts]


def _held_alerted() -> Path:
    from harness import workqueue as wq
    return wq.root() / "disk-pause-alerted"


def disk_held(now: float | None = None, measure=None) -> dict | None:
    """Lift a disk pause whose volume has room again; else alert each PAUSE_REALERT_S with free space and growers. #2066."""
    from harness import contention, cuts, heartbeat, queue_hold, queue_pause
    now = time.time() if now is None else now
    queue_hold.lift([queue_pause._pause_flag()])
    body = queue_pause.body()
    disk = queue_hold.disk_of(body) if body else None
    if disk is None:
        _held_alerted().unlink(missing_ok=True)
        return None
    try:
        last = float(_held_alerted().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        last = queue_hold.since(body) or now
        _held_alerted().write_text(str(last), encoding="utf-8")
    if now - last < contention.PAUSE_REALERT_S:
        return None
    _held_alerted().write_text(str(now), encoding="utf-8")
    cuts.cut("deploy_pause_realert", "disk pause holding the queue alerted again", dropped=1)
    taken = queue_hold.since(body) or last
    desc = (f"the queue has been paused {heartbeat.ago(now - taken)} for disk: "
            f"{queue_hold.free_said(disk['path'])}, it lifts itself at "
            f"{queue_hold.resume_gib()} GiB ({queue_hold.reason(body)})")
    return alert(DISK_HELD, {"MONIT_SERVICE": "system_data", "MONIT_EVENT": "held", "MONIT_DESCRIPTION": desc},
                 measure=measure, clock=lambda: now)


def open_failure(service: str, home: Path | None = None) -> dict | None:
    """The alert that paged for `service` and has not recovered since, if any."""
    return next((a for a in still_open(alerts(0, home)) if a.get("service") == service), None)


def _lasted(entry: dict, opened: dict) -> str:
    """How long the failure `opened` lasted, from the cycles monit waited before each alert; recorded in `entry`."""
    from harness import heartbeat
    kind, at = opened.get("kind"), float(opened.get("at") or 0)
    held = {"memory": MEMORY_WARN_S, "service": SERVICE_DOWN_S, "store": SERVICE_DOWN_S}.get(kind)
    lead = (cycles(held) - 1) * CYCLE_S if held else 0
    lag = (cycles(MEMORY_CALM_S) - 1) * CYCLE_S if kind == "memory" else 0
    if lag:
        from harness import cuts
        cuts.cut("harness/monitor.py:MEMORY_CALM_S", f"monit {opened.get('service')} recovery held {lag} s of calm")
    entry["failed_at"], entry["down_s"] = at, round(entry["at"] - lag - (at - lead))
    when = time.strftime("%m-%d %H:%M", time.localtime(at))
    return f"; {'episode' if kind == 'memory' else 'down'} about {heartbeat.ago(entry['down_s'])} (alerted {when})"


def _bound(kind: str, what: str) -> None:
    """Record the threshold that fired as a cut, as every other limit is."""
    from harness import cuts
    if kind == "disk":
        cuts.cut("harness/monitor.py:DISK_ALERT_GIB", what)
    elif kind == "disk-pause":
        cuts.cut("harness/monitor.py:DISK_PAUSE_GIB", what)
    elif kind == "memory":
        cuts.cut("harness/monitor.py:MEMORY_WARN_S", what)
    elif kind in ("service", "store"):
        cuts.cut("harness/monitor.py:SERVICE_DOWN_S", what)


def alerts(since: float, home: Path | None = None) -> list[dict]:
    try:
        lines = alerts_path(home).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            got = json.loads(ln)
        except ValueError:
            continue
        if isinstance(got, dict) and float(got.get("at") or 0) >= since:
            out.append(got)
    return out


def still_open(found: list[dict]) -> list[dict]:
    """The alerts whose service has not recovered since."""
    last = {}
    for a in found:
        if a.get("kind") == "du":
            continue
        last[a.get("service")] = a
    return [a for a in last.values() if a.get("kind") != RECOVERED]


def reconcile(passing: set[str], home: Path | None = None, clock=time.time) -> list[dict]:
    """Close each open alert whose service monit reports passing: a monit restart drops the recovery it owed. #2150."""
    now, out = clock(), []
    for a in still_open(alerts(0, home)):
        if a.get("service") not in passing:
            continue
        note = f"reconciled: monit reports {a['service']} passing now; its recovery was lost when monit restarted"
        entry = {"at": now, "kind": RECOVERED, "service": a["service"], "event": "reconciled", "description": note,
                 "message": f"{RECOVERED}: {a['service']}: {note}", "failed_at": a.get("at"), "reconciled": True,
                 "held": "not sent: reconciled from monit's live state, so no page"}
        record(entry, home)
        out.append(entry)
    return out


def morning(since: float, run=None, which=None, home: Path | None = None) -> dict:
    """The brief's monitor section: monit's summary and the alerts in the window."""
    if run is None:
        run = subprocess.run
    if which is None:
        which = shutil.which
    monit, rc = which("monit"), rc_path(home)
    out = {"alerts": alerts(since, home), "summary": [], "why": ""}
    if not monit:
        out["why"] = "monit is not installed"
    elif not rc.is_file():
        out["why"] = "monit is not configured: soh monitor install"
    else:
        running, out["summary"] = summary(monit, rc, run=run)
        if not running:
            out["why"] = "monit is not running"
    return out


def line(a: dict) -> str:
    when = time.strftime("%H:%M", time.localtime(float(a.get("at") or 0)))
    held = " (not sent)" if a.get("held") else ""
    return f"{when} {a.get('kind')} {a.get('service')}: {a.get('description')}{held}"
