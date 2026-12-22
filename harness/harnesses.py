"""Loop-level candidates: a pinned harness or workflow run over a lane's own runner, with its cost (#2509)."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

DECLARATIONS = Path(__file__).with_name("harnesses.yaml")
LANES = ("agent", "repo")
IN_REPO = "in-repo"
#: Pins that name a moving target, not a version.
FLOATING = ("", "latest", "main", "master", "head", "stable", "dev", "nightly")
_NAME = re.compile(r"[a-z][a-z0-9-]*")
_VERSION = re.compile(r"\d+(\.\d+)*")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
#: What an external harness's argv template may name; each is filled per case.
PLACEHOLDERS = ("task", "model", "api_base", "steps", "context", "trajectory", "work", "bin", "temperature", "max_tokens")
TRAJECTORY_FORMATS = ("mini-swe-agent", "gptme-json")


@dataclass(frozen=True)
class Cost:
    """What a harness spent on one case, as the exam compares it."""
    local_tokens: int = 0
    cloud_tokens: int = 0
    wall_s: float = 0.0
    tool_calls: int = 0

    def metrics(self) -> dict:
        return {"harness_local_tokens": self.local_tokens, "harness_cloud_tokens": self.cloud_tokens,
                "harness_wall_s": round(self.wall_s, 3), "harness_tool_calls": self.tool_calls}


@dataclass(frozen=True)
class Outcome:
    """A harness run: the graded row and what it cost."""
    result: object
    cost: Cost


@dataclass(frozen=True)
class Declared:
    name: str
    note: str
    source: str
    pin: str
    lanes: tuple
    control: bool
    runner: str
    #: An external runner's installation and command line; empty for an in-repo harness.
    external: dict = field(default_factory=dict, compare=False)
    #: Whether the loop crosses it with each lane's incumbent without anyone typing it.
    cross: bool = False
    #: A workflow runner's prompts; empty for any other runner.
    workflow: dict = field(default_factory=dict, compare=False)
    #: Each fix that makes an earlier decline of this harness's crossings wrong; the loop reopens what predates it.
    reopen: tuple = field(default=(), compare=False)


@dataclass(frozen=True)
class Reopen:
    """Declines of a harness's crossings decided before `before` (an ISO-8601 instant) are reopened, for `why`."""
    before: str
    why: str

    def at(self) -> float:
        from datetime import datetime, timezone
        got = datetime.fromisoformat(self.before.replace("Z", "+00:00"))
        return (got if got.tzinfo else got.replace(tzinfo=timezone.utc)).timestamp()


def cost_of(metrics: dict, wall_s: float, cloud: bool) -> Cost:
    """The Cost behind a lane row's metrics: the loop's tokens count as cloud when its base is, else local."""
    tokens = sum(int((metrics or {}).get(k) or 0) for k in ("prompt_tokens", "completion_tokens"))
    return Cost(0 if cloud else tokens, tokens if cloud else 0, wall_s, int((metrics or {}).get("agent_tool_calls") or 0))


class Implementation:
    """How a declared harness runs a case over the lane's runner for the base model."""

    def __init__(self, declared: Declared | None = None):
        self.declared = declared

    def prepare(self) -> None:
        """Untimed setup the first case should not pay for: an install."""

    def execute(self, case, lane_runner, run_dir: Path | None) -> Outcome:
        raise NotImplementedError


class Identity(Implementation):
    """The lane's own loop, unchanged: the control."""

    def execute(self, case, lane_runner, run_dir: Path | None) -> Outcome:
        started = time.perf_counter()
        row = lane_runner.run(case)
        wall = time.perf_counter() - started
        return Outcome(row, cost_of(row.metrics, wall, bool(getattr(lane_runner, "cloud", False))))


def _external(declared: Declared | None = None) -> Implementation:
    from evals.runners.external import External
    return External(declared)


def _workflow(declared: Declared | None = None) -> Implementation:
    from evals.runners.workflow import PlanEditTest
    return PlanEditTest(declared)


IMPLEMENTATIONS = {"identity": Identity, "external": _external, "workflow": _workflow}
#: The lanes a runner can drive, when it is narrower than the harness lanes.
RUNNER_LANES = {"workflow": ("agent",)}
#: Placeholders a workflow's prompts may name, each required.
WORKFLOW_PROMPTS = {"plan": ("task",), "act": ("task", "plan")}


def _external_row(name: str, row: dict, pin: str) -> dict:
    """An external harness's block, checked so what is installed and run is fixed and reproducible."""
    got = dict(row.get("external") or {})
    if not _VERSION.fullmatch(pin):
        raise ValueError(f"{name}: an external pin {pin!r} must be an exact release such as 1.2.3")
    for key in ("package", "entry"):
        if not _WORD.fullmatch(str(got.get(key) or "")):
            raise ValueError(f"{name}: external.{key} {got.get(key)!r} is not a package or command name")
    if not _DATE.fullmatch(str(got.get("resolved_by") or "")):
        raise ValueError(f"{name}: external.resolved_by must be the YYYY-MM-DD its dependencies are resolved as of")
    if got.get("format") not in TRAJECTORY_FORMATS:
        raise ValueError(f"{name}: external.format {got.get('format')!r} is not one of {', '.join(TRAJECTORY_FORMATS)}")
    argv = got.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise ValueError(f"{name}: external.argv must be a list of strings")
    unknown = {m for a in argv for m in re.findall(r"\{(\w*)\}", a)} - set(PLACEHOLDERS)
    if unknown:
        raise ValueError(f"{name}: external.argv names {sorted(unknown)}, not among {', '.join(PLACEHOLDERS)}")
    env = got.get("env") or {}
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        raise ValueError(f"{name}: external.env must map names to strings")
    unknown = {m for v in env.values() for m in re.findall(r"\{(\w*)\}", v)} - set(PLACEHOLDERS)
    if unknown:
        raise ValueError(f"{name}: external.env names {sorted(unknown)}, not among {', '.join(PLACEHOLDERS)}")
    return {**got, "argv": list(argv), "env": dict(env), "resolved_by": str(got["resolved_by"])}


def _workflow_row(name: str, row: dict) -> dict:
    """A workflow harness's prompts, checked so each names what it is filled with and nothing else."""
    got = row.get("workflow")
    if not isinstance(got, dict) or set(got) != set(WORKFLOW_PROMPTS):
        raise ValueError(f"{name}: workflow must hold exactly the prompts {', '.join(WORKFLOW_PROMPTS)}")
    for key, wanted in WORKFLOW_PROMPTS.items():
        text = got[key]
        if not isinstance(text, str) or set(re.findall(r"\{(\w*)\}", text)) != set(wanted):
            raise ValueError(f"{name}: workflow.{key} must name {', '.join(wanted)} and no other placeholder")
    return dict(got)


def _reopens(name: str, row: dict) -> tuple:
    """A harness's reopen entries, each an instant that parses and a reason that says what was fixed."""
    out = []
    for item in row.get("reopen") or []:
        item = item if isinstance(item, dict) else {}
        entry = Reopen(str(item.get("before") or ""), str(item.get("why") or "").strip())
        try:
            entry.at()
        except ValueError:
            raise ValueError(f"{name}: reopen.before {entry.before!r} must be an ISO-8601 instant such as 2026-12-22T14:50:40Z") from None
        if not entry.why:
            raise ValueError(f"{name}: a reopen names why the earlier declines were wrong")
        out.append(entry)
    return tuple(sorted(out, key=lambda e: e.at()))


def from_row(row: dict, where: str = "a harness") -> Declared:
    """The declaration a row describes; ValueError naming the row for anything that would not run or not reproduce."""
    name = str(row.get("name") or "").strip()
    if not _NAME.fullmatch(name):
        raise ValueError(f"{where}: name {name!r} must be lower-case letters, digits and dashes")
    lanes = tuple(row.get("lanes") or LANES)
    if not set(lanes) <= set(LANES):
        raise ValueError(f"{name}: lanes {sorted(set(lanes) - set(LANES))} are not harness lanes ({', '.join(LANES)})")
    source, pin = str(row.get("source") or "").strip(), str(row.get("pin") or "").strip()
    if source != IN_REPO and not source.startswith("https://"):
        raise ValueError(f"{name}: source {source!r} must be an https URL or {IN_REPO}")
    if pin.lower() in FLOATING:
        raise ValueError(f"{name}: pin {pin!r} is not a fixed version")
    runner = str(row.get("runner") or "")
    if runner not in IMPLEMENTATIONS:
        raise ValueError(f"{name}: runner {runner!r} is not one of {', '.join(sorted(IMPLEMENTATIONS))}")
    external = _external_row(name, row, pin) if runner == "external" else {}
    if external and source == IN_REPO:
        raise ValueError(f"{name}: an external harness names the https source it is installed from")
    workflow = _workflow_row(name, row) if runner == "workflow" else {}
    if runner == "workflow" and source != IN_REPO:
        raise ValueError(f"{name}: a workflow is in the repo, not installed from {source}")
    if not set(lanes) <= set(RUNNER_LANES.get(runner, LANES)):
        raise ValueError(f"{name}: runner {runner} drives {', '.join(RUNNER_LANES.get(runner, LANES))}, not {', '.join(lanes)}")
    return Declared(name, str(row.get("note") or ""), source, pin, lanes, bool(row.get("control")), runner, external,
                    bool(row.get("cross")), workflow, _reopens(name, row))


def load(path: Path = DECLARATIONS) -> list[Declared]:
    import yaml
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [from_row(r, f"{path.name} harness {i}") for i, r in enumerate(data.get("harnesses") or [], 1)]


def methods_of(declared: list[Declared]) -> list:
    """Each declaration as a method of harness.methods, so its spec parses, its lanes and control are read there."""
    from harness.methods import Method
    return [Method(d.name, f"{d.name}:<base>", d.lanes, "", d.note, _build, crosses=d.cross,
                   extra={"harness": d, "control": d.control, "source": "" if d.source == IN_REPO else d.source,
                          "pin": d.pin}) for d in declared]


def of(spec: str) -> Declared | None:
    """The declared harness a candidate spec names, or None."""
    from harness import methods
    try:
        parsed = methods.parse(spec)
    except ValueError:
        return None
    return parsed.method.extra.get("harness") if parsed else None


def _build(parsed, base_builder, outdir):
    from evals.runners.harness import HarnessRunner
    declared = parsed.method.extra["harness"]
    return HarnessRunner(base_builder(parsed.base), declared, IMPLEMENTATIONS[declared.runner](declared), outdir)

