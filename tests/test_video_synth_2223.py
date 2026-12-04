"""The video lane grown by grid cases, sizes and lengths h3 can make, each with a still clip that must fail. #2223."""
import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from evals import importers
from evals.core import CHECKERS, load_cases
from evals.importers import video_synth
from harness import holdout, power
from harness.engines import resolve

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="needs ffmpeg and ffprobe")
SHIPPED = [c for c in load_cases(importers.CASES / "video") if c.id.startswith("video-")]
KINDS = {k: [c for c in SHIPPED if c.id.startswith(f"video-{k}-")] for k in video_synth.KINDS}
#: sha256 of the hand-written case the lane held before this import.
FOX_RUN = "e345ca6a2013bfc141ac7ac442caf138140cb1ae9f8f1b8597d7d63f421c7a43"
#: Live gate 2026-12-01: the incumbent's measured rate on its one case, alpha 0.025, effect 0.2.
LIVE = {"rate": 0.923, "alpha": 0.025, "effect": 0.2, "need": 117}
FEW = 3


def clip(path, width, height, frames, moving=True):
    source = "testsrc" if moving else "color=c=gray"
    sep = ":" if "=" in source else "="
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", f"{source}{sep}size={width}x{height}:rate=24", "-frames:v", str(frames),
                    "-pix_fmt", "yuv420p", str(path)], check=True, capture_output=True)
    return path


def scored(case, path):
    return CHECKERS["video"](str(path), case)


def test_the_hand_written_case_is_byte_for_byte_what_it_was():
    got = hashlib.sha256((importers.CASES / "video" / "fox-run.yaml").read_bytes()).hexdigest()
    assert got == FOX_RUN


def test_the_committed_cases_are_what_the_importer_writes(tmp_path):
    importers.run("video_synth", root=tmp_path)
    made = {p.name: p.read_bytes() for p in (tmp_path / "video" / "video_synth").glob("*.yaml")}
    shipped = {p.name: p.read_bytes() for p in (importers.CASES / "video" / "video_synth").glob("*.yaml")}
    assert made == shipped and len(made) == video_synth.COUNT


def test_every_case_is_a_grid_one_h3_can_meet_and_none_asks_a_size_it_cannot_make():
    assert list(KINDS) == ["grid"] and len(KINDS["grid"]) == video_synth.COUNT
    assert len(SHIPPED) == 150 and all(c.id.startswith("video-grid-") for c in SHIPPED)
    assert all(video_synth.h3_can(c) for c in SHIPPED)
    assert all(w % 32 == 0 and h % 32 == 0 for w, h, _ in map(video_synth.asked, SHIPPED))
    assert len({(c.prompt, tuple(sorted(c.params.items()))) for c in SHIPPED}) == len(SHIPPED)


def test_the_grid_cases_are_the_ones_the_450_case_import_wrote():
    assert sorted(c.id for c in SHIPPED) == [f"video-grid-{n:04d}" for n in range(150)]
    assert [r["item"] for r in video_synth.fetch()] == list(range(0, 450, 3))


def test_no_case_costs_more_than_the_incumbents_one_case_in_pixels():
    assert all(video_synth.asked(c)[0] * video_synth.asked(c)[1] <= 256 * 256 for c in SHIPPED)
    assert all(video_synth.asked(c)[2] == 22 for c in SHIPPED)


@needs_ffmpeg
def test_a_moving_clip_passes_a_grid_case_and_a_planted_still_clip_fails_it(tmp_path):
    for c in KINDS["grid"][:FEW]:
        w, h, n = video_synth.asked(c)
        assert scored(c, clip(tmp_path / "ok.mp4", w, h, n)).ok, c.id
        assert not scored(c, clip(tmp_path / "still.mp4", w, h, n, moving=False)).ok, c.id


@needs_ffmpeg
def test_a_grid_case_passes_the_clip_h3_makes(tmp_path):
    for c in KINDS["grid"][:FEW]:
        assert scored(c, clip(tmp_path / "h3.mp4", *video_synth.h3_makes(c))).ok


def test_h3_refuses_a_length_off_its_grid_before_the_run_and_takes_one_on_it():
    eng = resolve("h3")
    for frames in (23, 30, 38, 40, 55, 70):
        with pytest.raises(ValueError, match="asked for"):
            eng.argv("a fox", Path("o.mp4"), {"frames": frames})
    with pytest.raises(ValueError):
        eng.argv("a fox", Path("o.mp4"), {"seconds": 2})
    for frames in (22, 39, 56):
        assert "--frames" in eng.argv("a fox", Path("o.mp4"), {"frames": frames})
    assert all(video_synth.on_grid(f) == (f in (22, 39, 56, 73)) for f in (22, 23, 39, 40, 56, 73, 74))


def test_the_gate_reads_enough_holdout_only_when_the_incumbent_is_projected_at_its_live_rate():
    split = holdout.assign("video", load_cases(importers.CASES / "video"))
    assert len(split.holdout) < LIVE["need"]
    projected = [LIVE["rate"]] * len(split.holdout)
    assert power.power(projected, LIVE["effect"], 1, LIVE["alpha"], rho=1.0) < 0.8
