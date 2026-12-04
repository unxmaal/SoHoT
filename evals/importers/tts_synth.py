"""Generated tts cases: seeded English sentences, the sentence itself the reference transcript. #603.

Numbers run from 2 to 9999, two, three and four digits equally often; the scorer
accepts "one hundred five" and "one hundred and five" alike (#606). Items from
EXTENDED_FROM on also draw ordinals, decimals and comma-grouped numbers (#2224).
"""
from __future__ import annotations

import hashlib
import random
import re
import sys

from evals.importers import Imported, provenance

LANE = "tts"
VERSION = "2"
SEED = 603
COUNT = 1300
#: Items below this draw as they always did, so every shipped case stays byte for byte.
EXTENDED_FROM = 800
SOURCE = f"generated:evals.importers.tts_synth v{VERSION} seed {SEED}"
DATASET = "SoHoT generated tts cases"
URL = "https://github.com/unxmaal/SoHoT/blob/main/evals/importers/tts_synth.py"
LICENSE = "generated"
#: A generator has no upstream commit; this pins its version and seed instead.
REVISION = hashlib.sha1(SOURCE.encode("utf-8")).hexdigest()
_KEY = "tts-synth"
MAX_WER = 0.2
SPANS = [(2, 99), (100, 999), (1000, 9999)]

NAMES = ["Anna", "David", "Maria", "James", "Sarah", "Peter", "Laura", "Daniel",
         "Emma", "Thomas", "Grace", "Henry", "Olivia", "Lucas", "Nina", "Oscar"]
CITIES = ["London", "Paris", "Tokyo", "Chicago", "Berlin", "Madrid", "Sydney",
          "Toronto", "Boston", "Denver", "Rome", "Dublin"]

TEMPLATES = [
    "{name} counted {n} boxes on Monday, then {m} more; was that enough?",
    "Hey {name}, did you really see {n} ducks, or was it just {m}?",
    "Wait, {name}: are the {n} apples ripe, or still {m} days away?",
    "So {name}, if {n} people came, why were there only {m} chairs?",
    "{name}, could you pass the {n} books, and leave the other {m} behind?",
    "Really, {name}? You finished {n} laps, then asked for {m} more?",
    "Listen closely, {name}: the {n} bells rang, then {m} more times.",
    "Did the {n} cats really chase {m} mice all evening, {name}?",
    "Alright, {name}; shall we count {n} stars, or wait for {m}?",
    "{name}, why are there {n} questions, but only {m} answers here?",
    "Guess what, {name}: I met {n} old friends, and {m} brand new ones.",
    "Hold on, {name}; the {n} tickets cost {m} dollars in total, right?",
    "Come now, {name}, can {n} runners beat {m} cyclists in a week?",
    "So {n} slices remain, {name}, and {m} were served already?",
    "{name}, please confirm: {n} windows open, plus {m} tabs; is that correct?",
    "You painted {n} fences, {name}, then did {m} more by dusk?",
    "If {n} birds flew north, {name}, where did the other {m} stay?",
    "Quick now, {name}: grab {n} umbrellas, since {m} are still dry.",
    "Dear {name}, did the {n} letters arrive, or were they {m} days late?",
    "Excuse me, {name}; are these {n} keys for the {m} front doors?",
    "You solved {n} puzzles, {name}, then {m} bonus riddles too.",
    "Wait a moment, {name}; the {n} guests left, yet {m} just arrived.",
    "Listen, {name}; the {n} trains were delayed, so we waited {m} extra minutes.",
    "{name}, could {n} artists finish {m} murals before the festival?",
    "We bought {n} balloons, {name}, then popped {m} by noon.",
    "Alright {name}, report back: {n} files saved, and {m} still pending?",
    "Did you call {n} clients, {name}, or just {m} today?",
    "Quick question, {name}: {n} eggs for {m} people, is that fair?",
    "The {n} songs played, {name}, then {m} encores followed.",
    "Excuse me once more, {name}; are {n} seats left, or are all {m} taken?",
    "Hold tight, {name}; the {n} steps are steep, but only {m} remain.",
    "The flight to {city} left at gate {n}, and {name} sat in row {m}.",
    "\"Is {city} far?\" asked {name}; \"about {n} miles,\" said the driver.",
    "{name} spent {n} nights in {city} (and {m} more on the coast).",
    "In {city}, {name} found {n} bakeries; sadly, only {m} were open.",
    "The museum in {city} has {n} rooms, {name}, but we saw {m} of them.",
    "\"Pack {n} sweaters,\" {name} said, \"because {city} gets cold.\"",
    "{name} took bus {n} across {city}, then walked {m} blocks; tired yet?",
    "Why did {name} ship {n} crates to {city}, and not the {m} we ordered?",
    "The choir from {city} sang {n} hymns; {name} knew {m} of them by heart.",
]

#: Weights of the kinds an extended item draws; "count" is the original plain-number sentence.
KINDS = ["count"] * 4 + ["ordinal"] * 2 + ["decimal"] * 2 + ["grouped"] * 2
HARD_SPANS = [(100, 999), (1000, 9999)]
KIND_TEMPLATES = {
    "ordinal": [
        "{name} finished {n} in the race from {city}, and {m} in the rematch.",
        "Was it the {n} time {name} visited {city}, or only the {m}?",
        "On the {n} day of the trip, {name} reached {city}; the {m} was rainy.",
        "{name} crossed the line {n}, well ahead of the {m} runner from {city}.",
        "Listen, {name}: the {n} bell rang in {city}, then the {m} at noon.",
        "The {n} guest, {name}, arrived from {city} before the {m} did.",
    ],
    "decimal": [
        "{name} walked {n} miles in {city}, then {m} more along the river.",
        "The trip from {city} took {n} hours, {name}, not the {m} we planned.",
        "{name}, the parcel to {city} weighs {n} pounds, or about {m} kilos.",
        "Did {name} really drive {n} kilometres to {city}, or just {m}?",
        "The tank holds {n} litres, {name}; {city} is {m} miles away.",
        "{name} measured {n} metres of rope, enough for {m} trips to {city}.",
    ],
    "grouped": [
        "{city} has {n} residents, {name}, and {m} of them voted.",
        "{name} counted {n} bricks on the {city} wall, then {m} more.",
        "Did {n} fans reach {city}, {name}, or only {m}?",
        "The {city} library holds {n} books, {name}, and lends {m} a year.",
        "{name} raised {n} signatures in {city}, and {m} more online.",
        "Only {n} tickets sold in {city}, {name}, against {m} last year.",
    ],
}


def _ordinal(n: int) -> str:
    return f"{n}{'th' if n % 100 in (11, 12, 13) else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _written(kind: str, n: int, rng: random.Random) -> str:
    if kind == "ordinal":
        return _ordinal(n)
    if kind == "decimal":
        return f"{n}.{rng.randint(1, 9)}"
    return f"{n:,}"


def _draw(rng: random.Random, kind: str) -> str:
    if kind == "count":
        n = m = 0
        while n == m:
            n, m = (rng.randint(*rng.choice(SPANS)) for _ in range(2))
        return rng.choice(TEMPLATES).format(name=rng.choice(NAMES), n=n, m=m, city=rng.choice(CITIES))
    spans = [(1000, 9999)] if kind == "grouped" else HARD_SPANS
    n = m = 0
    while n == m:
        n, m = (rng.randint(*rng.choice(spans)) for _ in range(2))
    return rng.choice(KIND_TEMPLATES[kind]).format(
        n=_written(kind, n, rng), m=_written(kind, m, rng), name=rng.choice(NAMES), city=rng.choice(CITIES))


def fetch(seed: int = SEED, count: int = COUNT) -> list[dict]:
    """The seeded draws, one row per case; a sentence already drawn is drawn again."""
    out, seen = [], set()
    for i in range(count):
        rng = random.Random(f"{_KEY}:{VERSION}:{seed}:{i}")
        kind = random.Random(f"{_KEY}:{VERSION}:{seed}:kind:{i}").choice(KINDS) if i >= EXTENDED_FROM else "count"
        sentence = ""
        while not sentence or sentence in seen:
            sentence = _draw(rng, kind)
        seen.add(sentence)
        out.append({"item": i, "seed": seed, "sentence": sentence, "kind": kind})
    return out


def convert(row: dict) -> Imported:
    att = provenance(sys.modules[__name__], row["item"],
                     "a template filled with a name, a city and two numbers")
    att.update(version=VERSION, seed=row["seed"])
    if row.get("kind", "count") != "count":
        att["kind"] = row["kind"]
    return Imported({"id": f"tts-synth-{row['item']:04d}", "modality": LANE, "language": "en",
                     "prompt": row["sentence"], "assert": {"max_wer": MAX_WER},
                     "attribution": att})


#: The negative control, as what the ear heard: the sentence passes, silence or one fixed sentence does not.
RESPONDERS = {
    "reference": lambda case: case.prompt,
    "silence": lambda case: "",
    "fixed": lambda case: TEMPLATES[0].format(name=NAMES[0], n=2, m=3, city=CITIES[0]),
}


_DIGIT_WORDS = "zero one two three four five six seven eight nine".split()


def misread(sentence: str) -> str:
    """The planted bad reading: every number said digit by digit, each digit one too high."""
    return re.sub(r"\d[\d,]*(?:\.\d+)?(?:st|nd|rd|th)?",
                  lambda m: " ".join(_DIGIT_WORDS[(int(c) + 1) % 10] for c in m.group() if c.isdigit()), sentence)


def passes(case, heard: str) -> bool:
    """What the tts checker decides when the ear heard `heard`."""
    from harness.checks import speech
    return speech.wer(case.prompt, heard, case.language) <= case.assertions["max_wer"]
