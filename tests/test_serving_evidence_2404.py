"""A content failure's row keeps the answer, who served it and the planted word, and `soh serving` quotes them (#2404)."""
from __future__ import annotations

import base64
import json
import sys
import time

import pytest

from harness import cli, engines, exclusive
from harness import serving_probe as sp
from tests.test_serving_probe_2320 import by_lane, fake  # noqa: F401  (the fixture)

SERVED = {"result": "OPFN", "spec": "hf-ocr:Some/Reader", "engine": "hf-ocr/Reader", "runtime": ""}


@pytest.fixture
def ocr_names_itself(fake, monkeypatch):  # noqa: F811
    real = fake.call

    def call(name, args):
        got = real(name, args)
        return {**got, "structuredContent": SERVED} if name == "ocr" else got
    monkeypatch.setattr(fake, "call", call)
    return fake


def test_an_ocr_answer_without_the_plant_writes_its_excerpt_the_served_model_and_the_word(ocr_names_itself):
    ocr_names_itself.answers["ocr"] = "OPFN " + "x" * 900
    row = by_lane(sp.run_once(ocr_names_itself.url))["ocr"]
    assert row["ok"] is False and "planted word OPEN" in row["reason"]
    assert row["answer"] == ("OPFN " + "x" * 900)[:500] and len(row["answer"]) == 500
    assert row["served"] == "spec=hf-ocr:Some/Reader engine=hf-ocr/Reader" and row["planted"] == "OPEN"


def test_a_failure_whose_tool_names_no_model_still_keeps_the_answer(fake):
    fake.answers["ocr"] = "nothing"
    row = by_lane(sp.run_once(fake.url))["ocr"]
    assert row["answer"] == "nothing" and row["planted"] == "OPEN" and "served" not in row


def test_a_passing_row_has_the_same_shape_as_before(ocr_names_itself):
    ocr_names_itself.answers["ocr"] = "OPEN"
    row = by_lane(sp.run_once(ocr_names_itself.url))["ocr"]
    assert row["ok"] is True and set(row) == {"lane", "at", "seconds", "ok", "reason"}


def test_other_lanes_keep_the_answer_on_a_content_failure_and_not_on_a_call_failure(fake):
    fake.answers["svg"] = "<html/>"
    fake.delay["web"] = 0
    fake.tools = [t for t in ("svg", "web", "code", "ocr") if t != "web"]
    rows = by_lane(sp.run_once(fake.url))
    assert rows["svg"]["answer"] == "<html/>" and "planted" not in rows["svg"]
    assert rows["web"]["reason"] == "no route" and "answer" not in rows["web"]


def test_the_server_keeps_the_evidence_and_caps_it(tmp_path, monkeypatch):
    mcp_server = pytest.importorskip("harness.mcp_server")
    monkeypatch.setattr(sp, "shipped_path", lambda: tmp_path / "rows.jsonl")
    row = {"lane": "ocr", "at": 1.0, "seconds": 2.0, "ok": False, "reason": "r", "answer": "a" * 900, "served": "s" * 900, "planted": "OPEN", "junk": 1}
    assert mcp_server.serving_rows([row]) == 1
    kept = sp.load(tmp_path / "rows.jsonl")[0]
    assert len(kept["answer"]) == 500 and len(kept["served"]) == 200 and kept["planted"] == "OPEN" and "junk" not in kept


def test_soh_serving_quotes_the_answer_the_model_and_the_plant(tmp_path, capsys):
    path = tmp_path / "rows.jsonl"
    sp.append(path, [{"lane": "ocr", "at": time.time() - 60, "seconds": 11.0, "ok": False, "reason": "wrong type: the answer lacks the planted word OPEN",
                      "answer": "OPFN", "served": "spec=hf-ocr:Some/Reader", "planted": "OPEN"}])
    assert cli.main(["serving", "--rows", str(path)]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    line = next(ln for ln in text.splitlines() if ln.startswith("ocr"))
    assert "answer 'OPFN'" in line and "served spec=hf-ocr:Some/Reader" in line and "planted OPEN" in line
    assert cli.main(["serving", "--json", "--rows", str(path)]) == 0
    out = capsys.readouterr()
    got = json.loads(next(ln for ln in (out.out + out.err).splitlines() if ln.startswith("{")))["lanes"]["ocr"]["last_failure"]
    assert got["answer"] == "OPFN" and got["planted"] == "OPEN"


def test_the_ocr_tool_names_the_spec_and_engine_that_read_the_image(monkeypatch, tmp_path):
    mcp_server = pytest.importorskip("harness.mcp_server")
    from harness import delegate

    def build(spec):
        return engines.Engine(name="hf-ocr/Reader", spec=spec, modality="ocr", output_suffix=".txt", timeout=30.0,
                              argv=lambda p, out, params: [sys.executable, "-c", "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text('OPEN')", str(out)])

    class Held:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(mcp_server, "_ocr_engine", build)
    monkeypatch.setattr(delegate, "lane_model", lambda lane, chosen=None: "hf-ocr:Some/Reader")
    monkeypatch.setattr(exclusive, "held", Held)
    monkeypatch.setattr(mcp_server, "OUTDIR", tmp_path)
    got = mcp_server.ocr(base64.b64encode(sp.ocr_png()).decode())
    assert got.content[0].text == "OPEN"
    assert got.structured_content == {"result": "OPEN", "spec": "hf-ocr:Some/Reader", "engine": "hf-ocr/Reader", "runtime": ""}
