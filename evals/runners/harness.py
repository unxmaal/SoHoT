"""The runner that runs a declared harness over a lane's own runner and records its cost (#2509)."""
from __future__ import annotations

from pathlib import Path

from evals.core import Case
from evals.runners.base import BaseRunner


class HarnessRunner(BaseRunner):
    """A declared harness over the lane's own runner for the base model; its row carries the harness's cost."""

    def __init__(self, base: BaseRunner, declared, implementation, run_dir: Path | None = None):
        self.base = base
        self.declared = declared
        self.implementation = implementation
        self.run_dir = run_dir
        self.candidate = f"{declared.name}/{base.candidate}"
        self.cloud = bool(getattr(base, "cloud", False))

    def __getattr__(self, name):
        # Only for what the wrapper does not hold: the lane runner's own knobs (served_ctx, gateway, model).
        if name == "base":
            raise AttributeError(name)
        return getattr(self.base, name)

    @property
    def cuttable(self) -> bool:
        return self.base.cuttable

    def warm(self) -> None:
        self.base.warm()
        self.implementation.prepare()

    def cut_off(self) -> str:
        return self.base.cut_off()

    def stopped_by(self) -> tuple[str, str]:
        return self.base.stopped_by()

    def timing(self) -> dict:
        return self.base.timing()

    def score_kwargs(self) -> dict:
        return self.base.score_kwargs()

    def run(self, case: Case):
        self.base.screening = self.screening
        outcome = self.implementation.execute(case, self.base, self.run_dir)
        row = outcome.result
        row.candidate = self.candidate
        row.metrics = {**(row.metrics or {}), **outcome.cost.metrics()}
        return row
