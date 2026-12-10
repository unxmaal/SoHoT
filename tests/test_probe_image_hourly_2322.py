"""The serving probe attempts the image lane once an hour, writes no image row on a skipped pass, and runs the others every pass. #2322."""
import json
import time

import pytest

from harness import serving_probe as sp
from tests.test_serving_probe_2320 import by_lane, fake  # noqa: F401 - fixture


def test_a_first_pass_attempts_image_and_records_it(fake, tmp_path):
    state = tmp_path / sp.STATE_FILE
    before = time.time()
    got = by_lane(sp.run_once(fake.url, state))
    assert sorted(got) == sorted(sp.LANES) and got["image"]["ok"] is True
    assert json.loads(state.read_text(encoding="utf-8"))["image_at"] >= before


def test_a_pass_inside_the_interval_writes_no_image_row_and_keeps_every_other_lane(fake, tmp_path):
    state = tmp_path / sp.STATE_FILE
    sp.run_once(fake.url, state)
    first = state.read_text(encoding="utf-8")
    got = by_lane(sp.run_once(fake.url, state))
    assert sorted(got) == sorted(set(sp.LANES) - {"image"}) and all(r["ok"] for r in got.values())
    assert state.read_text(encoding="utf-8") == first, "a skipped pass is not an attempt"


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/serving_probe.py:_attempted")
def test_the_image_lane_is_due_again_once_the_interval_has_passed(fake, tmp_path):
    state = tmp_path / sp.STATE_FILE
    state.write_text(json.dumps({"image_at": time.time() - sp.IMAGE_EVERY_S - 1}), encoding="utf-8")
    assert "image" in by_lane(sp.run_once(fake.url, state))
    assert "image" not in by_lane(sp.run_once(fake.url, state))


@pytest.mark.parametrize("text", ["", "garbage", "[]", '{"image_at": "x"}'])
def test_a_state_nothing_can_read_leaves_image_due(tmp_path, text):
    state = tmp_path / sp.STATE_FILE
    state.write_text(text, encoding="utf-8")
    assert sp.image_due(state, time.time()) is True


def test_an_unreachable_server_writes_an_image_row_only_when_it_is_due(tmp_path):
    state = tmp_path / sp.STATE_FILE
    assert "image" in by_lane(sp.run_once("http://127.0.0.1:9/mcp", state))
    assert "image" not in by_lane(sp.run_once("http://127.0.0.1:9/mcp", state))


def test_the_pass_the_probe_runs_from_main_keeps_its_state_next_to_the_rows(fake, tmp_path):
    rows = tmp_path / "rows.jsonl"
    assert sp.main(["run", "--url", fake.url, "--rows", str(rows)]) == 0
    assert (tmp_path / sp.STATE_FILE).exists()
    assert sp.main(["run", "--url", fake.url, "--rows", str(rows)]) == 0
    assert [r["lane"] for r in sp.load(rows)].count("image") == 1
