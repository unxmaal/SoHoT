"""The extract holdout grown with cases the incumbent can still fail, so the lane gate has room to see a win. #2221."""
from collections import Counter

from evals import importers
from evals.core import load_cases
from evals.importers import extract_synth
from harness import holdout, power

#: Live `soh adopt --power --table`, 2026-12-01: the incumbent failed 53 of 699 holdout cases, at alpha 0.025 and effect +0.10.
LIVE_FAILED, LIVE_HELD, LIVE_ALPHA, EFFECT = 53, 699, 0.025, 0.10
#: Recipe's failure rate on the incumbent (32 of 42), the one measured case shape the hard families repeat.
RECIPE_FAIL = 0.76
#: The other eleven synth families failed 3 of 503 live holdout cases.
SATURATED_FAIL = 3 / 503
RECIPE_SHAPED = ("stock_list", "materials")
ROWS = extract_synth.fetch()
HARD = [r for r in ROWS if r["item"] >= extract_synth.BASE]


def _shipped_hard_holdout():
    side = holdout.for_lane("extract")
    by_item = {r["item"]: r for r in HARD}
    cases = load_cases(importers.CASES / "extract" / "extract_synth")
    return [by_item[int(c.id[-4:])] for c in cases
            if c.id.startswith("extract-synth-") and int(c.id[-4:]) in by_item and side.side(c.id) == "holdout"]


def test_the_hard_cases_follow_every_older_one_and_leave_them_alone():
    assert len(ROWS) == extract_synth.COUNT == extract_synth.BASE + extract_synth.HARD_COUNT
    assert ROWS[:extract_synth.BASE] == extract_synth.fetch(count=extract_synth.BASE)
    assert not any("wrong" in r for r in ROWS[:extract_synth.BASE])
    assert {r["family"] for r in HARD} == {f.__name__ for f in extract_synth.HARD}
    assert not {r["family"] for r in ROWS[:extract_synth.BASE]} & {f.__name__ for f in extract_synth.HARD}


def test_each_hard_case_asks_for_one_line_and_its_value_is_the_start_of_that_line():
    for r in HARD:
        lines = [x.lstrip("- ") for x in r["context"].split("\n")]
        assert lines.count(r["wrong"]) == 1, r["item"]
        assert r["wrong"].startswith(r["answers"][0]) and r["wrong"] != r["answers"][0], r["item"]
        assert r["answers"][0] not in r["question"], r["item"]


def test_the_planted_wrong_reply_fails_and_the_value_alone_passes():
    cases = {c.id: c for c in load_cases(importers.CASES / "extract" / "extract_synth")}
    for r in HARD:
        case = cases[f"extract-synth-{r['item']:04d}"]
        assert extract_synth.passes(case, r["answers"][0]), r["item"]
        assert not extract_synth.passes(case, r["wrong"]), r["item"]
        assert not extract_synth.passes(case, "unknown")


def test_hard_cases_are_dated_after_the_older_ones_and_carry_their_own_transform():
    cases = load_cases(importers.CASES / "extract" / "extract_synth")
    import yaml
    for c in cases:
        att = yaml.safe_load(c.source.read_text(encoding="utf-8"))["attribution"]
        hard = int(c.id[-4:]) >= extract_synth.BASE
        assert att["date"] == (extract_synth.HARD_DATE if hard else extract_synth.DATE), c.id
        assert (att["transform"] == extract_synth.HARD_TRANSFORM) is hard


def test_no_hard_family_floods_the_set_or_the_holdout():
    held = _shipped_hard_holdout()
    assert len(held) >= 150
    for family, n in Counter(r["family"] for r in held).items():
        assert n <= len(held) * 0.25, (family, n)
    assert max(Counter(r["family"] for r in HARD).values()) - min(Counter(r["family"] for r in HARD).values()) <= 1


def test_the_gate_reaches_power_point_eight_when_only_the_recipe_shaped_families_fail_at_recipes_rate():
    held = _shipped_hard_holdout()
    shaped = sum(1 for r in held if r["family"] in RECIPE_SHAPED)
    failed = LIVE_FAILED + round(shaped * RECIPE_FAIL)
    total = LIVE_HELD + len(held)
    rates = [0.0] * failed + [1.0] * (total - failed)
    assert power.power(rates, EFFECT, 1, LIVE_ALPHA, rho=1.0) >= power.TARGET
    before = [0.0] * LIVE_FAILED + [1.0] * (LIVE_HELD - LIVE_FAILED)
    assert power.power(before, EFFECT, 1, LIVE_ALPHA, rho=1.0) < 0.3


def test_more_cases_of_the_saturated_families_alone_would_not_have_reached_it():
    rates = [0.0] * LIVE_FAILED + [1.0] * (LIVE_HELD - LIVE_FAILED)
    more = 1500
    grown = rates + [0.0] * round(more * SATURATED_FAIL) + [1.0] * (more - round(more * SATURATED_FAIL))
    assert power.power(grown, EFFECT, 1, LIVE_ALPHA, rho=1.0) < power.TARGET
