"""The served ocr route reads hf-ocr specs on the CPU unless the spec names a device. #2421."""
import base64
import sys

import pytest

mcp_server = pytest.importorskip("harness.mcp_server", reason="needs the `mcp` group: uv run --group mcp pytest")

from harness import delegate, engines, exclusive  # noqa: E402
from harness import serving_probe as sp  # noqa: E402

HF = "hf-ocr:PaddlePaddle/PaddleOCR-VL-1.6"


@pytest.fixture
def specs(monkeypatch, tmp_path):
    got = []

    def build(spec):
        got.append(spec)
        return engines.Engine(name=spec, spec=spec, modality="ocr", output_suffix=".txt", timeout=30.0,
                              argv=lambda prompt, out, params: [sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write('OPEN')", str(out)])

    monkeypatch.setattr(mcp_server, "_ocr_engine", build)
    monkeypatch.setattr(delegate, "lane_model", lambda lane, chosen=None: chosen or HF)
    monkeypatch.setattr(exclusive, "held", lambda *a, **k: __import__("contextlib").nullcontext())
    monkeypatch.setattr(mcp_server, "OUTDIR", tmp_path)
    return got


def _read(**kw):
    return mcp_server.ocr(base64.b64encode(sp.ocr_png()).decode(), **kw)


def test_the_adopted_hf_ocr_spec_is_read_on_the_cpu(specs):
    got = _read()
    assert specs == [HF + ",device=cpu"]
    assert got.structured_content["spec"] == HF + ",device=cpu"


def test_a_spec_that_names_a_device_keeps_it(specs):
    _read(model=HF + ",dtype=float32,device=mps")
    assert specs == [HF + ",dtype=float32,device=mps"]


def test_options_without_a_device_gain_one(specs):
    _read(model=HF + ",dtype=float32")
    assert specs == [HF + ",dtype=float32,device=cpu"]


def test_other_engines_are_left_alone(specs):
    _read(model="osocr:auto")
    assert specs == ["osocr:auto"]
