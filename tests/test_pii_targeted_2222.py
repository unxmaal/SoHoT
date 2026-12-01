"""The pii holdout grown by sentences the adopted incumbent misses, and hard negatives it marks. #2222."""
import hashlib
import json
import re

import pytest

from evals import importers
from evals.core import load_cases
from evals.importers import pii_synth
from harness import holdout, power

SHIPPED = load_cases(importers.CASES / "pii" / "pii_synth")
ROWS = {f"pii-synth-{r['item']:04d}": r for r in pii_synth.fetch()}
NEW = [c for c in SHIPPED if ROWS[c.id]["item"] >= pii_synth.TARGETED_FROM]
OLD_KINDS = {k for r in pii_synth.fetch(count=pii_synth.TARGETED_FROM) for k in r["kinds"]}
NEW_KINDS = sorted({k for c in NEW for k in ROWS[c.id]["kinds"]} - OLD_KINDS)
#: sha256 of the first 1440 rows as #2182 shipped them.
FIRST_1440 = "d7ff0665134828c463f514400d0ad1e36e8a921374cabbc88719ffa159ec7c5b"
#: Live gate 2026-12-01 (hf-pii/privacy-filter, deterministic): holdout 417, 59 of them failed, alpha 0.025, effect 0.1.
LIVE = {"holdout": 417, "fails": 59, "alpha": 0.025, "effect": 0.1}
#: The adopted incumbent failed this share of the new cases when run over them (measured locally, 240 cases).
MISS_FLOOR = 0.6


def _marks(answer: str, case) -> bool:
    return importers.negative_control([case], {"x": lambda c: answer}, pii_synth.passes)["x"][0] == 1


def test_the_first_1440_cases_are_byte_identical_to_the_ones_shipped_before():
    got = hashlib.sha256(json.dumps(pii_synth.fetch(count=pii_synth.TARGETED_FROM), sort_keys=True).encode()).hexdigest()
    assert got == FIRST_1440
    assert pii_synth.fetch()[: pii_synth.TARGETED_FROM] == pii_synth.fetch(count=pii_synth.TARGETED_FROM)
    assert pii_synth.VERSION == "1" and pii_synth.SEED == 603


def test_the_targeted_cases_each_hold_one_personal_value_or_none_and_add_four_kinds():
    assert len(NEW) == pii_synth.COUNT - pii_synth.TARGETED_FROM
    assert all(len(ROWS[c.id]["labels"]) <= 1 for c in NEW)
    assert {"acct", "plate", "tokkey", "url"} <= set(NEW_KINDS)
    assert all(sum(k in ROWS[c.id]["kinds"] for c in NEW) >= 2 for k in NEW_KINDS)
    none = sum(1 for c in NEW if not ROWS[c.id]["labels"])
    assert 0.15 * len(NEW) < none < 0.4 * len(NEW)


def test_the_new_values_are_fake_by_construction():
    for c in NEW:
        for label, kind in zip(ROWS[c.id]["labels"], ROWS[c.id]["kinds"]):
            if kind == "acct":
                assert re.fullmatch(r"000\d{7}", label)
            elif kind == "tokkey":
                assert label.startswith("tok_test_")
            elif kind == "url":
                assert label.startswith("https://example.com/")
            elif kind == "plate":
                assert re.fullmatch(r"[A-Z]{3}-\d{4}", label)


@pytest.mark.parametrize("kind", sorted({k for r in pii_synth.fetch()[pii_synth.TARGETED_FROM:] for k in r["kinds"]}))
def test_each_targeted_kind_has_a_planted_reply_that_fails_it_and_a_reference_that_passes_it(kind):
    cases = [c for c in NEW if kind in ROWS[c.id]["kinds"]]
    assert cases
    for c in cases:
        assert _marks(pii_synth.RESPONDERS["reference"](c), c), c.id
        assert not _marks(pii_synth.RESPONDERS["nothing"](c), c), c.id
        assert not _marks(pii_synth.RESPONDERS["planted"](c), c), c.id


def test_each_targeted_hard_negative_fails_a_mark_everything_reply_and_passes_a_do_nothing_one():
    none = [c for c in NEW if not ROWS[c.id]["labels"]]
    assert none
    for c in none:
        assert not _marks(pii_synth.RESPONDERS["everything"](c), c), c.id
        assert not _marks(pii_synth.RESPONDERS["planted"](c), c), c.id
        assert _marks(pii_synth.RESPONDERS["nothing"](c), c), c.id
        assert not pii_synth.LAN_LIKE.search(c.prompt)


def test_the_new_holdout_cases_reach_the_gate_power_at_the_incumbents_measured_miss_share():
    split = holdout.assign("pii", SHIPPED)
    new = [i for i in split.holdout if ROWS[i]["item"] >= pii_synth.TARGETED_FROM]
    fails = LIVE["fails"] + int(MISS_FLOOR * len(new))
    held = LIVE["holdout"] + len(new)
    rates = [0.0] * fails + [1.0] * (held - fails)
    assert power.power(rates, LIVE["effect"], 1, LIVE["alpha"], 1.0) >= 0.8
    short = [1.0] * (LIVE["holdout"] - LIVE["fails"]) + [0.0] * LIVE["fails"]
    assert power.power(short, LIVE["effect"], 1, LIVE["alpha"], 1.0) < 0.8
