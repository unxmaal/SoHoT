"""Loop-level candidates: a pinned harness or workflow run over a lane's own runner, with its cost (#2509)."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

DECLARATIONS = Path(__file__).with_name("harnesses.yaml")
LANES = ("agent", "repo")
IN_REPO = "in-repo"
#: Pins that name a moving target, not a version.
FLOATING = ("", "latest", "main", "master", "head", "stable", "dev", "nightly")
_NAME = re.compile(r"[a-z][a-z0-9-]*")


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


def cost_of(metrics: dict, wall_s: float, cloud: bool) -> Cost:
    """The Cost behind a lane row's metrics: the loop's tokens count as cloud when its base is, else local."""
    tokens = sum(int((metrics or {}).get(k) or 0) for k in ("prompt_tokens", "completion_tokens"))
    return Cost(0 if cloud else tokens, tokens if cloud else 0, wall_s, int((metrics or {}).get("agent_tool_calls") or 0))


class Implementation:
    """How a declared harness runs a case over the lane's runner for the base model."""

    def execute(self, case, lane_runner, run_dir: Path | None) -> Outcome:
        raise NotImplementedError


class Identity(Implementation):
    """The lane's own loop, unchanged: the control."""

    def execute(self, case, lane_runner, run_dir: Path | None) -> Outcome:
        started = time.perf_counter()
        row = lane_runner.run(case)
        wall = time.perf_counter() - started
        return Outcome(row, cost_of(row.metrics, wall, bool(getattr(lane_runner, "cloud", False))))


IMPLEMENTATIONS = {"identity": Identity}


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
    return Declared(name, str(row.get("note") or ""), source, pin, lanes, bool(row.get("control")), runner)


def load(path: Path = DECLARATIONS) -> list[Declared]:
    import yaml
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [from_row(r, f"{path.name} harness {i}") for i, r in enumerate(data.get("harnesses") or [], 1)]


def methods_of(declared: list[Declared]) -> list:
    """Each declaration as a method of harness.methods, so its spec parses, its lanes and control are read there."""
    from harness.methods import Method
    return [Method(d.name, f"{d.name}:<base>", d.lanes, "", d.note, _build, crosses=False,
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
    return HarnessRunner(base_builder(parsed.base), declared, IMPLEMENTATIONS[declared.runner](), outdir)

