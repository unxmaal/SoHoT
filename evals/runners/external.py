"""An external harness over an agent case: a pinned PyPI agent run jailed on the case's sandbox, graded by the lane (#2509)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from evals import harness_jail as jail
from evals.core import Case
from evals.runners import agent
from evals.runners.base import BaseRunner, RunnerError
from harness import completion, harnesses, knobs, reasons

ENVS_DIR = "harness-envs"
MARK = "installed.json"
#: The context window a harness is told when the lane serves none.
CONTEXT_FALLBACK = 32768


def env_dir(declared, home: Path | None = None) -> Path:
    from harness import paths
    return Path(home or paths.home()) / ENVS_DIR / f"{declared.name}-{declared.pin}"


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def mark_of(declared) -> dict:
    """What an install is keyed by: change any of it and the installed copy is not the declared one."""
    ext = declared.external
    return {"version": declared.pin, "resolved_by": ext["resolved_by"], "package": ext["package"], "entry": ext["entry"]}


def installed(declared, home: Path | None = None) -> Path | None:
    """The venv bin dir of the pinned install, when its mark matches the declaration and its entry point is there."""
    root = env_dir(declared, home)
    try:
        mark = json.loads((root / MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return root / "venv" / "bin" if mark == mark_of(declared) and (root / "venv" / "bin" / declared.external["entry"]).is_file() else None


def install(declared, home: Path | None = None, run=None) -> Path:
    """Install the pin into its own venv under the sandbox with the network open to the index; RunnerError otherwise."""
    if run is None:
        run = subprocess.run
    from harness import runtime_trials as rt, stages
    if (got := installed(declared, home)) is not None:
        return got
    if not rt.can_sandbox():
        raise RunnerError(f"{declared.name}: installing runs under sandbox-exec (macOS); this host has none",
                          failure_class=reasons.HARNESS_ERROR)
    root, ext = env_dir(declared, home), declared.external
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    uv, venv = shutil.which("uv") or "uv", root / "venv"
    steps = [[uv, "venv", "--no-config", "--python", sys.executable, venv],
             [uv, "pip", "install", "--no-config", "--python", rt._python(venv, sys.platform),
              "--index-url", rt.PYPI_INDEX, "--exclude-newer", f"{ext['resolved_by']}T23:59:59Z",
              f"{ext['package']}=={declared.pin}"]]
    for argv in steps:
        rc, out = rt._sandbox_run(argv, root, True, rt.INSTALL_TIMEOUT_S, run)
        if rc:
            raise RunnerError(f"{declared.name}: `{' '.join(map(str, argv[1:3]))}` exited {rc}: {out.strip()[-300:]}",
                              failure_class=reasons.HARNESS_ERROR)
    site = rt.site_packages(venv)
    got = stages.dist_versions(site).get(_norm(ext["package"]), "") if site else ""
    if got != declared.pin:
        raise RunnerError(f"{declared.name}: the venv holds {ext['package']} {got or 'nothing'}, not {declared.pin}",
                          failure_class=reasons.HARNESS_ERROR)
    if not (venv / "bin" / ext["entry"]).is_file():
        raise RunnerError(f"{declared.name}: the install has no {ext['entry']} command", failure_class=reasons.HARNESS_ERROR)
    (root / MARK).write_text(json.dumps(mark_of(declared)), encoding="utf-8")
    return venv / "bin"


def fill(text: str, values: dict) -> str:
    """text with each {name} of the declared placeholders replaced; nothing else in it is read as a template."""
    return re.sub(r"\{(\w+)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)


def _text(content) -> str:
    if isinstance(content, list):
        return "".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
    return str(content or "")


def parse_trajectory(data: dict, fmt: str) -> tuple[list, str, str]:
    """(lane-shaped steps, the final submission, why it stopped) from a mini-swe-agent trajectory."""
    if fmt != "mini-swe-agent":
        raise ValueError(f"unknown trajectory format {fmt}")
    steps, messages = [], data.get("messages") or []
    for i, m in enumerate(messages):
        if m.get("role") != "assistant":
            continue
        extra = m.get("extra") or {}
        usage = ((extra.get("response") or {}).get("usage")) or {}
        later = messages[i + 1:]
        results = []
        for r in later[:len(extra.get("actions") or [])]:
            if r.get("role") != "tool":
                break
            results.append(r)
        calls = [{"name": "bash", "parsed": True, "schema_ok": True, "real": True, "valid": True,
                  "ok": bool(k < len(results) and (results[k].get("extra") or {}).get("returncode") == 0)}
                 for k, _ in enumerate(extra.get("actions") or [])]
        rec = {"step": len(steps) + 1, "calls": calls}
        for key in ("prompt_tokens", "completion_tokens"):
            if isinstance(usage.get(key), int):
                rec[key] = usage[key]
        steps.append(rec)
    info = data.get("info") or {}
    status = str(info.get("exit_status") or "")
    stopped = {"Submitted": "answered", "LimitsExceeded": "step cap", "TimeExceeded": "time cap"}.get(status, status or "ended")
    final = str(info.get("submission") or "")
    if not final and stopped == "answered":
        # The submit command prints nothing after its marker, so the answer is the message that ran it.
        final = next((_text(m.get("content")) for m in reversed(messages) if m.get("role") == "assistant"), "")
    return steps, final, stopped


def parse_gptme(text: str) -> tuple[list, str, str]:
    """(lane-shaped steps, the final answer, why it stopped) from gptme's JSON-lines output; anything that is not a message is its own log."""
    msgs = []
    for line in text.splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if isinstance(m, dict) and m.get("type") == "message":
            msgs.append(m)
    steps = []
    for i, m in enumerate(msgs):
        if m.get("role") != "assistant":
            continue
        usage = ((m.get("metadata") or {}).get("usage")) or {}
        nxt = msgs[i + 1] if i + 1 < len(msgs) else {}
        ran = nxt.get("role") == "system"
        rec = {"step": len(steps) + 1, "calls": ([{"name": "shell", "parsed": True, "schema_ok": True, "real": True, "valid": True,
                                                  "ok": "error" not in _text(nxt.get("content")).lower()}] if ran else [])}
        for key, src in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens")):
            if isinstance(usage.get(src), int):
                rec[key] = usage[src]
        steps.append(rec)
    if not steps:
        raise ValueError("no assistant message in the output")
    final = next(_text(m.get("content")) for m in reversed(msgs) if m.get("role") == "assistant")
    return steps, final, "answered"


def read_run(fmt: str, work: Path) -> tuple[list, str, str]:
    """The run's steps, final answer and stop, from the file its format is written to: trajectory.json, or the harness's own output."""
    if fmt == "gptme-json":
        return parse_gptme((work / "harness.log").read_text(encoding="utf-8", errors="replace"))
    return parse_trajectory(json.loads((work / "trajectory.json").read_text(encoding="utf-8")), fmt)


class ExternalRunner(BaseRunner):
    """One external harness on the lane's cases: the lane's sandbox, grade and score, the harness's own loop."""
    cuttable = False

    def __init__(self, declared, lane, bin_dir: Path, run_dir: Path | None):
        self.declared = declared
        self.lane = lane
        self.bin_dir = bin_dir
        self.run_dir = run_dir
        self.candidate = lane.candidate
        self.cloud = bool(getattr(lane, "cloud", False))
        self.last_stop: tuple[str, str] = ("", "")

    def stopped_by(self) -> tuple[str, str]:
        return self.last_stop

    def values(self, case: Case, first: str, work: Path, cap: int, port: int) -> dict:
        sampling = {"temperature": completion.DEFAULT_TEMPERATURE, **(getattr(self.lane, "sampling", None) or {})}
        return {"task": first, "model": self.lane.model, "api_base": f"http://127.0.0.1:{port}/v1", "steps": cap,
                "context": getattr(self.lane, "served_ctx", None) or CONTEXT_FALLBACK,
                "trajectory": work / "trajectory.json", "work": work, "bin": self.bin_dir,
                "temperature": sampling["temperature"], "max_tokens": self.lane.max_tokens}

    def environment(self, values: dict) -> dict:
        work = Path(values["work"])
        for d in ("home", "tmp"):
            (work / d).mkdir(parents=True, exist_ok=True)
        env = {"PATH": f"{self.bin_dir}:/usr/bin:/bin", "HOME": str(work / "home"), "TMPDIR": str(work / "tmp"),
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "NO_COLOR": "1"}
        env.update({k: fill(v, values) for k, v in (self.declared.external.get("env") or {}).items()})
        return env

    def generate(self, case: Case):
        started = time.perf_counter()
        self.last_stop = ("", "")
        ext = self.declared.external
        try:
            port = jail.loopback_port(self.lane.gateway)
        except jail.JailError as exc:
            raise RunnerError(str(exc), failure_class=reasons.HARNESS_ERROR) from exc
        cap = agent.step_cap(case)
        timeout = float(case.params.get("timeout_s") or agent.CASE_TIMEOUT_S)
        box, first = agent.setup(case, getattr(self.lane, "count", None))
        scratch = None
        try:
            if self.run_dir is not None:
                work = Path(self.run_dir) / "harness" / case.id
                shutil.rmtree(work, ignore_errors=True)
            else:
                work = scratch = Path(tempfile.mkdtemp(prefix="soh-harness-"))
            work.mkdir(parents=True, exist_ok=True)
            values = self.values(case, first, work, cap, port)
            argv = [str(self.bin_dir / ext["entry"]), *(fill(a, values) for a in ext["argv"])]
            try:
                rc, tail, late = jail.run(argv, work=work, repo_dir=box.root, port=port, env=self.environment(values),
                                          timeout=timeout, readable=[self.bin_dir.parent, *jail.runtime_paths(self.bin_dir / "python")])
            except (jail.JailError, OSError) as exc:
                raise RunnerError(f"{self.declared.name}: {exc}", failure_class=reasons.HARNESS_ERROR) from exc
            if late:
                raise RunnerError(f"{self.declared.name} timed out after {timeout:g}s", failure_class=reasons.TIMEOUT,
                                  limit=knobs.limit("agent_case_timeout_s", timeout, "s"))
            try:
                steps, final, stopped = read_run(ext["format"], work)
            except (OSError, ValueError) as exc:
                raise RunnerError(f"{self.declared.name} exited {rc} with no readable trajectory: {tail.strip()[-300:]}",
                                  failure_class=reasons.HARNESS_ERROR) from exc
        except BaseException:
            box.cleanup()
            raise
        finally:
            if scratch is not None:
                shutil.rmtree(scratch, ignore_errors=True)
        if stopped == "step cap":
            self.last_stop = (reasons.STEP_CAP, knobs.limit("agent_steps_scale", agent.MAX_STEPS_SCALE, "factor"))
        elif stopped == "time cap":
            self.last_stop = (reasons.TIMEOUT, knobs.limit("agent_case_timeout_s", timeout, "s"))
        return agent.finish(case, box, steps, final, stopped, started), 0


class External(harnesses.Implementation):
    """The external runner: the pinned harness installed on first use, then run once per case through ExternalRunner."""

    def __init__(self, declared=None, home: Path | None = None, run=None):
        if run is None:
            run = subprocess.run
        super().__init__(declared)
        self.home, self.run = home, run

    def prepare(self) -> None:
        install(self.declared, self.home, self.run)

    def execute(self, case, lane_runner, run_dir):
        bin_dir = install(self.declared, self.home, self.run)
        shim = ExternalRunner(self.declared, lane_runner, bin_dir, run_dir)
        shim.screening = getattr(lane_runner, "screening", False)
        started = time.perf_counter()
        row = shim.run(case)
        return harnesses.Outcome(row, harnesses.cost_of(row.metrics, time.perf_counter() - started, shim.cloud))
