"""The tts holdout grown to the gate's live need, with ordinals, decimals and grouped numbers. #2224."""
import hashlib
import json
import re
import subprocess

import pytest

from evals import importers
from evals.core import load_cases
from evals.importers import tts_synth
from harness import continuous, holdout
from harness.checks import speech

#: Live `soh lane-gate status`, 2026-12-01: tts needed 298 holdout cases at incumbent sd 0.150 and alpha 0.025.
TARGET = 298
LIVE_SD = 0.150
MARGIN = 1.1
OLD_COUNT = 800
#: sha256 over the first 800 sentences as shipped before #2224.
OLD_SHA256 = "8294e8256d18ad030fff929347e102190def3881463049b37a1e256b232ee47f"
NEW_KINDS = ("ordinal", "decimal", "grouped")


@pytest.fixture(scope="module")
def rows():
    return tts_synth.fetch()


def test_the_holdout_clears_the_live_need_with_room_and_the_model_reaches_power(rows):
    cases = load_cases(importers.CASES / "tts")
    n = len(holdout.assign("tts", cases).holdout)
    assert n >= TARGET * MARGIN, n
    model = continuous.Model(continuous.metric_of("tts"), LIVE_SD * MARGIN)
    assert model.power_cells(n, continuous.effect_for("tts"), 0.025) >= 0.8


def test_the_first_800_sentences_are_those_already_shipped(rows):
    got = hashlib.sha256(json.dumps([r["sentence"] for r in rows[:OLD_COUNT]]).encode()).hexdigest()
    assert got == OLD_SHA256
    assert {r["kind"] for r in rows[:OLD_COUNT]} == {"count"}


def test_the_shipped_case_files_gained_only_new_files():
    out = subprocess.run(["git", "diff", "--name-status", "origin/main", "--", "evals/cases/tts"],
                         capture_output=True, text=True, cwd=importers.CASES.parent.parent)
    if out.returncode:
        pytest.skip("no origin/main to compare with")
    assert not [ln for ln in out.stdout.splitlines() if not ln.startswith("A")], out.stdout


def test_every_new_kind_is_drawn_and_written_as_its_surface_form(rows):
    by = {k: [r["sentence"] for r in rows if r["kind"] == k] for k in NEW_KINDS}
    assert all(len(v) >= 50 for v in by.values()), {k: len(v) for k, v in by.items()}
    assert all(re.search(r"\d(st|nd|rd|th)\b", s) for s in by["ordinal"])
    assert all(re.search(r"\d\.\d\b", s) for s in by["decimal"])
    assert all(re.search(r"\b\d,\d{3}\b", s) for s in by["grouped"])


def test_each_new_kind_reads_right_for_the_scorer_and_the_planted_misreading_fails(rows):
    for kind in NEW_KINDS:
        for r in (r for r in rows if r["kind"] == kind):
            assert speech.wer(r["sentence"], r["sentence"]) == 0, r
            assert speech.wer(r["sentence"], tts_synth.misread(r["sentence"])) > tts_synth.MAX_WER, r


def test_a_spoken_ordinal_decimal_and_grouped_number_passes_the_pass_mark():
    assert speech.wer("Anna came 1287th.", "Anna came one thousand two hundred eighty seventh.") == 0
    assert speech.wer("It is 874.8 miles.", "It is eight hundred seventy four point eight miles.") == 0
    assert speech.wer("It has 9,098 books.", "It has nine thousand ninety eight books.") == 0


def test_the_planted_misreading_says_each_digit_alone():
    assert tts_synth.misread("Row 1,287 held the 21st, 3.5") == "Row two three nine eight held the three two, four six"


def test_the_ordinal_suffix_follows_the_last_two_digits():
    assert [tts_synth._ordinal(n) for n in (101, 112, 1022, 1103, 9999)] == ["101st", "112th", "1022nd", "1103rd", "9999th"]


def test_converted_new_kinds_record_their_kind_and_the_old_ones_do_not(rows):
    old, new = tts_synth.convert(rows[0]), tts_synth.convert(next(r for r in rows if r["kind"] == "ordinal"))
    assert "kind" not in old.case["attribution"]
    assert new.case["attribution"]["kind"] == "ordinal"
