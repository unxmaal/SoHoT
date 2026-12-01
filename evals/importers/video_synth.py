"""Generated video cases: the size and length asked for, on and off the grid h3 can honour. #2223.

The video scorer is structural, so the only way a clip fails it is by not being
the size or length asked for, or by not moving. h3 renders 5 + 17k frames and
sides in multiples of 32; a case asking for anything else cannot be met by it.
"""
from __future__ import annotations

import hashlib
import random
import sys

from evals.importers import Imported, provenance

LANE = "video"
VERSION = "1"
SEED = 2223
COUNT = 450
SOURCE = f"generated:evals.importers.video_synth v{VERSION} seed {SEED}"
DATASET = "SoHoT generated video cases"
URL = "https://github.com/unxmaal/SoHoT/blob/main/evals/importers/video_synth.py"
LICENSE = "generated"
REVISION = hashlib.sha1(SOURCE.encode("utf-8")).hexdigest()
_KEY = "video-synth"
#: One kind in three: grid (h3 can meet it), frames and size (it cannot).
KINDS = ("grid", "frames", "size")
#: The largest area of a case, fox-run's own 256x256: no case costs the incumbent more.
MAX_AREA = 256 * 256
MIN_SIDE = 128
#: h3 draws sides in multiples of 32 and frames as 5 + 17k, 22 the least it will make.
SIDE_STEP = 32
FRAME_STEP = 17
FRAME_BASE = 5
MIN_FRAMES = 22
FPS = 24

SUBJECTS = ["a red fox", "a grey heron", "a small sailboat", "a cyclist", "a paper kite", "a freight train",
            "a street dancer", "a black cat", "a lighthouse keeper", "a horse", "a drone", "a swimmer",
            "a market vendor", "a snowplough", "a hot air balloon", "a skateboarder"]
ACTIONS = ["running", "turning slowly", "crossing the frame", "rising", "spinning", "walking away",
           "leaping", "drifting left", "circling", "speeding up", "waving", "bouncing"]
SETTINGS = ["through falling snow", "over a wet cobbled street", "at dusk by the sea", "in a pine forest",
            "across a desert road", "under neon signs", "on a foggy hill", "inside a glass greenhouse",
            "beside a frozen lake", "in heavy rain", "on a sunlit beach", "above a night city"]
CAMERAS = ["side view", "low angle", "wide shot", "handheld", "tracking shot", "overhead", "close up"]
STYLES = ["photographic", "35mm film", "documentary", "watercolour animation", "high contrast", "soft light"]


def grid_next(frames: int) -> int:
    """The frame count h3 renders for a request of `frames`: the next 5 + 17k, never under 22."""
    value = max(frames, MIN_FRAMES)
    rest = (value - FRAME_BASE) % FRAME_STEP
    return value if rest == 0 else value + FRAME_STEP - rest


def on_grid(frames: int) -> bool:
    return frames >= MIN_FRAMES and (frames - FRAME_BASE) % FRAME_STEP == 0


def side_up(side: int) -> int:
    """The side h3 would need for a request of `side`: the next multiple of 32."""
    return -(-side // SIDE_STEP) * SIDE_STEP


def _prompt(rng: random.Random) -> str:
    return (f"{rng.choice(SUBJECTS).capitalize()} {rng.choice(ACTIONS)} {rng.choice(SETTINGS)}, "
            f"{rng.choice(CAMERAS)}, {rng.choice(STYLES)}.")


def _size(rng: random.Random, step: int, off: bool) -> tuple[int, int]:
    """A width and height under MAX_AREA, multiples of `step`; with `off`, one of them not a multiple of 32."""
    sides = range(MIN_SIDE, 321, step)
    while True:
        w, h = rng.choice(sides), rng.choice(sides)
        if w * h <= MAX_AREA and bool(w % SIDE_STEP or h % SIDE_STEP) == off:
            return w, h


def _frames(rng: random.Random) -> dict:
    """A length h3 cannot make: under its floor, between two of its steps, or whole seconds that miss the grid."""
    form = rng.choice(("short", "between", "between", "seconds"))
    if form == "short":
        return {"frames": rng.randint(8, MIN_FRAMES - 1)}
    if form == "seconds":
        return {"seconds": rng.choice((1, 2, 3, 4))}
    while True:
        n = rng.randint(MIN_FRAMES + 1, 72)
        if not on_grid(n):
            return {"frames": n}


def fetch(seed: int = SEED, count: int = COUNT) -> list[dict]:
    """The seeded draws, one row per case, a kind in turn so the three stay equal."""
    out = []
    for i in range(count):
        rng = random.Random(f"{_KEY}:{VERSION}:{seed}:{i}")
        kind = KINDS[i % len(KINDS)]
        params: dict = {}
        if kind == "grid":
            params["width"], params["height"] = _size(rng, SIDE_STEP, False)
            params["frames"] = MIN_FRAMES
        elif kind == "frames":
            params["width"], params["height"] = _size(rng, SIDE_STEP, False)
            params.update(_frames(rng))
        else:
            params["width"], params["height"] = _size(rng, 16, True)
            params["frames"] = MIN_FRAMES
        params["seed"] = rng.randint(1, 99999)
        out.append({"item": i, "seed": seed, "kind": kind, "prompt": _prompt(rng), "params": params})
    return out


def convert(row: dict) -> Imported:
    att = provenance(sys.modules[__name__], row["item"],
                     "a seeded prompt with the size and length the clip must be")
    att.update(version=VERSION, seed=row["seed"])
    return Imported({"id": f"video-{row['kind']}-{row['item'] // len(KINDS):04d}", "modality": LANE,
                     "prompt": row["prompt"], "params": row["params"], "attribution": att})


def asked(case) -> tuple[int, int, int]:
    """(width, height, frames) the case asks for."""
    p = case.params
    frames = p["frames"] if p.get("frames") is not None else int(p["seconds"]) * FPS
    return int(p["width"]), int(p["height"]), int(frames)


def h3_makes(case) -> tuple[int, int, int]:
    """(width, height, frames) h3 renders for the case: its sides up to a multiple of 32, its frames up the grid."""
    w, h, n = asked(case)
    return side_up(w), side_up(h), grid_next(n)


def h3_can(case) -> bool:
    """Whether h3 renders exactly what the case asks for, so the structural check can pass it."""
    return h3_makes(case) == asked(case)
