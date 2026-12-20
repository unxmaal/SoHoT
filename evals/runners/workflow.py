"""An in-repo workflow over an agent case: a planning call, then the lane's own loop told to follow it and check (#2509)."""
from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from evals.runners.base import RunnerError
from harness import completion, harnesses, knobs, reasons


class PlanEditTest(harnesses.Implementation):
    """The plan is one tool-less call on the lane's gateway and model; the loop, sandbox and grader are the lane's."""

    def execute(self, case, lane_runner, run_dir: Path | None) -> harnesses.Outcome:
        started = time.perf_counter()
        prompts = self.declared.workflow
        plan, spent = self._plan(case, lane_runner, prompts["plan"].format(task=case.prompt))
        row = lane_runner.run(dataclasses.replace(case, prompt=prompts["act"].format(task=case.prompt, plan=plan)))
        metrics = dict(row.metrics or {})
        row.metrics = {**metrics, "workflow_plan_tokens": sum(spent.values())}
        counted = {k: int(metrics.get(k) or 0) + spent.get(k, 0) for k in ("prompt_tokens", "completion_tokens")}
        return harnesses.Outcome(row, harnesses.cost_of({**metrics, **counted}, time.perf_counter() - started,
                                                        bool(getattr(lane_runner, "cloud", False))))

    @staticmethod
    def _plan(case, lane_runner, prompt: str) -> tuple[str, dict]:
        """The plan text and the tokens it cost; a gateway that cannot plan fails the row with its cause."""
        try:
            got = lane_runner.chat([{"role": "user", "content": prompt}], model=lane_runner.model,
                                   gateway=lane_runner.gateway, timeout=lane_runner.step_seconds(),
                                   max_tokens=lane_runner.max_tokens, sampling=lane_runner.sampling or None)
        except completion.CompletionError as exc:
            raise RunnerError(f"{case.id}: the planning call failed: {exc}", failure_class=exc.failure_class or reasons.HARNESS_ERROR,
                              limit=knobs.limit_text(exc.limit)) from exc
        if not got.text.strip():
            raise RunnerError(f"{case.id}: the planning call returned no plan", failure_class=reasons.CONTENT_FAILED)
        usage = got.usage or {}
        return got.text.strip(), {k: int(usage.get(k) or 0) for k in ("prompt_tokens", "completion_tokens")}
