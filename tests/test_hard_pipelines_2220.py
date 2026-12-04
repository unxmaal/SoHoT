"""The code holdout grown past the lane gate's bar with 22-38 step string pipelines, each with a failing planted solution. #2220."""
import re

from evals import importers
from evals.core import load_cases
from evals.importers import code_synth
from harness import holdout

#: Live `soh lane-gate status`, 2026-12-01: holdout 726 at power 0.742, 755 needed for 0.8.
LIVE_HOLDOUT = 726
NEEDED = 755
SHIPPED = importers.CASES / "code" / "code_synth"
ROWS = code_synth.fetch()
HARD = ROWS[code_synth.HARD_FROM:]


def test_the_hard_pipelines_come_last_and_leave_every_older_case_alone():
    assert len(ROWS) == code_synth.COUNT > code_synth.HARD_FROM > code_synth.LONG_FROM
    assert ROWS[:code_synth.HARD_FROM] == code_synth.fetch(count=code_synth.HARD_FROM)


def test_every_hard_case_is_a_string_pipeline_past_the_old_longest():
    for row in HARD:
        steps = int(re.match(r"strs-(\d+)-steps", row["stratum"]).group(1))
        assert steps in code_synth.HARD_STEPS and steps > max(code_synth.LONG_STEPS), row["item"]


def test_the_holdout_clears_the_bar_with_room():
    got = len(holdout.for_lane("code").holdout)
    assert got >= LIVE_HOLDOUT + 2 * (NEEDED - LIVE_HOLDOUT), got


def test_a_planted_wrong_answer_fails_what_the_reference_passes_on_a_slice_of_the_hard_cases():
    cases = {c.id: c for c in load_cases(SHIPPED)}
    for row in HARD[::9]:
        case = cases[f"code-synth-{row['item']:04d}"]
        assert code_synth.passes(case, code_synth.RESPONDERS["reference"](case)), case.id
        assert not code_synth.passes(case, code_synth.RESPONDERS["wrong"](case)), case.id
        assert not code_synth.passes(case, code_synth.RESPONDERS["none"](case)), case.id
