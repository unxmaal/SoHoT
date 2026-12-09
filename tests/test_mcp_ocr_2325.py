"""The ocr MCP tool reads an image with the lane's adopted engine and returns the text. #2325."""
import base64
import sys

import pytest

mcp_server = pytest.importorskip("harness.mcp_server", reason="needs the `mcp` group: uv run --group mcp pytest")

from harness import delegate, engines, exclusive  # noqa: E402
from harness import serving_probe as sp  # noqa: E402



def _ctx(host):
    from types import SimpleNamespace as NS
    return NS(request_context=NS(request=NS(client=NS(host=host), scope={"server": ("192.0.2.9", 8899)})))


READER = "import sys, pathlib; pathlib.Path(sys.argv[2]).write_text('read %d bytes\\n' % len(pathlib.Path(sys.argv[1]).read_bytes()))"


@pytest.fixture
def lane(monkeypatch, tmp_path):
    seen = {"model": [], "params": [], "held": []}

    def build(spec):
        def argv(prompt, out, params):
            seen["params"].append(params)
            return [sys.executable, "-c", seen.get("script", READER), params["input"], str(out)]
        return engines.Engine(name=spec, spec=seen.get("spec", spec), argv=argv, modality="ocr", output_suffix=".txt", timeout=30.0)

    def lane_model(name, chosen=None):
        seen["model"].append((name, chosen))
        return chosen or "osocr:auto"

    class Held:
        def __init__(self, kind, **kw):
            seen["held"].append(kind)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(mcp_server, "_ocr_engine", build)
    monkeypatch.setattr(delegate, "lane_model", lane_model)
    monkeypatch.setattr(exclusive, "held", Held)
    monkeypatch.setattr(mcp_server, "OUTDIR", tmp_path)
    return seen


def test_the_tool_is_registered():
    assert "ocr" in {t.name for t in mcp_server.SERVER._tool_manager.list_tools()}


def test_base64_bytes_are_read_by_the_adopted_engine_and_the_text_comes_back(lane):
    png = sp.ocr_png()
    assert mcp_server.ocr(base64.b64encode(png).decode()).content[0].text == "read %d bytes" % len(png)
    assert lane["model"] == [("ocr", None)] and lane["held"] == []


def test_a_data_url_and_a_jpeg_are_accepted(lane):
    jpeg = b"\xff\xd8\xff\xe0" + b"x" * 20
    assert mcp_server.ocr("data:image/jpeg;base64," + base64.b64encode(jpeg).decode()).content[0].text == "read 24 bytes"
    assert lane["params"][-1]["input"].endswith(".jpg")


def test_a_model_given_is_the_one_asked_for(lane):
    mcp_server.ocr(base64.b64encode(sp.ocr_png()).decode(), model="osocr:rapidocr")
    assert lane["model"] == [("ocr", "osocr:rapidocr")]


def test_a_path_on_this_machine_is_read_in_place_for_a_local_caller(lane, tmp_path):
    img = tmp_path / "in.png"
    img.write_bytes(sp.ocr_png())
    mcp_server.ocr(str(img), ctx=_ctx("127.0.0.1"))
    assert lane["params"][-1]["input"] == str(img)


def test_a_path_from_another_machine_is_refused(lane, tmp_path):
    img = tmp_path / "in.png"
    img.write_bytes(sp.ocr_png())
    with pytest.raises(mcp_server.ToolError, match="only a caller on it"):
        mcp_server.ocr(str(img), ctx=_ctx("192.0.2.77"))
    assert lane["params"] == []


@pytest.mark.parametrize("image,word", [("not base64 !!", "base64"), (base64.b64encode(b"plain words").decode(), "PNG or JPEG")])
def test_input_that_is_not_an_image_is_refused_before_any_engine_runs(lane, image, word):
    with pytest.raises(mcp_server.ToolError, match=word):
        mcp_server.ocr(image)
    assert lane["params"] == []


def test_a_missing_path_is_refused(lane, tmp_path):
    with pytest.raises(mcp_server.ToolError, match="no image at"):
        mcp_server.ocr(str(tmp_path / "gone.png"))


def test_a_reader_that_fails_says_what_it_said(lane):
    lane["script"] = "import sys; sys.exit('weights not found')"
    with pytest.raises(mcp_server.ToolError, match="weights not found"):
        mcp_server.ocr(base64.b64encode(sp.ocr_png()).decode())


def test_a_reader_that_writes_nothing_is_an_error_not_an_empty_answer(lane):
    lane["script"] = "pass"
    with pytest.raises(mcp_server.ToolError, match="wrote nothing"):
        mcp_server.ocr(base64.b64encode(sp.ocr_png()).decode())


def test_a_model_reader_holds_the_gpu_and_the_os_reader_does_not(lane):
    lane["spec"] = "hf-ocr:Some/Model"
    mcp_server.ocr(base64.b64encode(sp.ocr_png()).decode())
    assert lane["held"] == ["ocr"]


WRITES_RECEIPT = ("import sys, pathlib, json; pathlib.Path(sys.argv[2]).write_text('OPEN'); "
                  "pathlib.Path(sys.argv[2] + '.runtime.json').write_text(json.dumps(%s))")


def test_the_device_attention_and_dtype_that_answered_come_back_with_the_text(lane):
    lane["script"] = WRITES_RECEIPT % "{'device': 'mps', 'attn': 'eager', 'dtype': 'bfloat16'}"
    got = mcp_server.ocr(base64.b64encode(sp.ocr_png()).decode())
    assert got.structured_content["runtime"] == "mps:eager:bfloat16"


def test_a_reader_with_no_receipt_names_no_runtime(lane):
    assert mcp_server.ocr(base64.b64encode(sp.ocr_png()).decode()).structured_content["runtime"] == ""


def test_a_wrong_answer_row_carries_the_runtime_that_gave_it(lane):
    lane["script"] = WRITES_RECEIPT.replace("'OPEN'", "'WL'") % "{'device': 'cpu', 'attn': 'default', 'dtype': 'float32'}"
    got = mcp_server.ocr(base64.b64encode(sp.ocr_png()).decode())
    assert "runtime=cpu:default:float32" in sp.served_by({"structuredContent": got.structured_content})


def test_a_receipt_that_cannot_be_read_is_not_the_same_as_no_receipt(lane):
    lane["script"] = "import sys, pathlib; pathlib.Path(sys.argv[2]).write_text('OPEN'); pathlib.Path(sys.argv[2] + '.runtime.json').write_text('{torn')"
    assert mcp_server.ocr(base64.b64encode(sp.ocr_png()).decode()).structured_content["runtime"] == "unreadable"
