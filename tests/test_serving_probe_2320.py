"""The serving probe against a fake MCP endpoint: pass, wrong type, timeout, no route, outage, shipping (#2320)."""
from __future__ import annotations

import base64
import json
import struct
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler

import pytest

from harness import serving_probe as sp
from harness.loopback import ThreadingHTTPServer

GOOD_SVG = '<svg xmlns="http://www.w3.org/2000/svg"><circle r="5"/></svg>'
GOOD = {"svg": GOOD_SVG, "web": "<html><body><h1>Hello</h1></body></html>", "code": "def add(a, b):\n    return a + b\n",
        "extract": '{"person": "Ana", "city": "Lisbon"}', "agent": "42", "ocr": "OPEN",
        "repo": "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n"}


def _png() -> bytes:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    return sp.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\0" * 8)) + chunk(b"IEND", b"")


def _span(p):
    at = sp.PII_TEXT.index(p)
    return {"start": at, "end": at + len(p), "label": "x", "text": p}


class Fake:
    def __init__(self):
        self.answers, self.tools, self.delay, self.shipped, self.sse = dict(GOOD), None, {}, [], False
        self.png, self.states, self.ship_fails = _png(), ["queued", "done"], False
        self.ocr_images, self.agent_reads = [], True
        self.pii_spans = [_span(sp.PII_PLANTED[0]), _span(sp.PII_PLANTED[1])]

    def call(self, name, args):
        time.sleep(self.delay.get(name, 0))
        text = lambda t: {"content": [{"type": "text", "text": t}]}  # noqa: E731
        if name in ("svg", "web", "code"):
            return text(self.answers[name])
        if name == "ocr":
            self.ocr_images.append(args["image"])
            return text(self.answers["ocr"])
        if name == "local_complete":
            return text(self.answers[args.get("lane", "extract")])
        if name == "agent_run":
            steps = [{"step": 1, "tool": "read_file", "arguments": {"path": "a.txt"}, "result": "17"}] if self.agent_reads else []
            return {"content": [], "structuredContent": {"answer": self.answers["agent"], "transcript": steps}}
        if name == "pii":
            return {"content": [], "structuredContent": {"text": "", "spec": "fake", "spans": self.pii_spans}}
        if name == "image":
            return {"content": [], "structuredContent": {"job": "j1", "state": "queued"}}
        if name == "job_status":
            return {"content": [], "structuredContent": {"job": "j1", "state": self.states.pop(0) if len(self.states) > 1 else self.states[0]}}
        if name == "job_result":
            return {"content": [{"type": "image", "data": base64.b64encode(self.png).decode(), "mimeType": "image/png"}]}
        if name == sp.SHIP_TOOL and self.ship_fails:
            return {"isError": True, "content": [{"type": "text", "text": "full"}]}
        if name == sp.SHIP_TOOL:
            self.shipped += args["rows"]
            return text(str(len(args["rows"])))
        return {"isError": True, "content": [{"type": "text", "text": "unknown tool " + name}]}


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    names = ["svg", "web", "code", "local_complete", "agent_run", "ocr", "pii", "image", "job_status", "job_result", sp.SHIP_TOOL]

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "id" not in msg:
                self.send_response(202)
                self.end_headers()
                return
            m, p = msg["method"], msg.get("params", {})
            if m == "initialize":
                res = {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "fake", "version": "0"}}
            elif m == "tools/list":
                res = {"tools": [{"name": n} for n in (f.tools if f.tools is not None else names)]}
            else:
                res = f.call(p["name"], p.get("arguments", {}))
            body = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res})
            if f.sse:
                body, kind = "event: message\ndata: " + body + "\n\n", "text/event-stream"
            else:
                kind = "application/json"
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Mcp-Session-Id", "s1")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    f.url = "http://127.0.0.1:%d/mcp" % srv.server_address[1]
    monkeypatch.setattr(sp, "POLL_S", 0.01)
    yield f
    srv.shutdown()


def by_lane(rows):
    return {r["lane"]: r for r in rows}


@pytest.mark.parametrize("sse", [False, True])
def test_every_active_lane_passes_through_its_route(fake, sse):
    fake.sse = sse
    got = by_lane(sp.run_once(fake.url))
    assert sorted(lane for lane, r in got.items() if r["ok"]) == ["agent", "code", "extract", "image", "ocr", "pii", "repo", "svg", "web"]
    assert list(got)[-1] == "image"


@pytest.mark.parametrize("lane,bad,word", [("svg", "<html></html>", "svg"), ("svg", "no markup here", ""), ("web", "just words", "html"),
                                           ("code", "def f(:", ""), ("code", "x = 1", "function"),
                                           ("extract", '{"person": "Ana"}', "city"), ("extract", "Ana, Lisbon", ""),
                                           ("ocr", "a sign on a door", "OPEN"),
                                           ("agent", "43", "42"), ("agent", "I cannot read files.", "42"), ("agent", "1042", "42"),
                                           ("repo", "return a + b", "diff"), ("repo", GOOD["repo"].replace("a + b", "a * b"), "test")])
def test_an_answer_of_the_wrong_type_fails_with_its_reason(fake, lane, bad, word):
    fake.answers[lane] = bad
    r = by_lane(sp.run_once(fake.url))[lane]
    assert r["ok"] is False and word in r["reason"] and r["reason"]


def _pii_reason(fake, spans):
    fake.pii_spans = spans
    return by_lane(sp.run_once(fake.url))["pii"]


def test_pii_passes_when_the_name_and_the_email_are_marked_and_nothing_else(fake):
    assert _pii_reason(fake, fake.pii_spans)["ok"] is True
    pieces = [{"start": 0, "end": 5}, {"start": 6, "end": 14}, _span(sp.PII_PLANTED[1])]
    assert _pii_reason(fake, pieces)["ok"] is True


@pytest.mark.parametrize("keep,word", [([1], "Maria Testwell"), ([0], "example.com"), ([], "Maria Testwell")])
def test_pii_fails_naming_the_planted_item_it_missed(fake, keep, word):
    got = _pii_reason(fake, [fake.pii_spans[i] for i in keep])
    assert got["ok"] is False and "wrong type" in got["reason"] and word in got["reason"]


def test_pii_fails_when_it_marks_anything_else(fake):
    at = sp.PII_TEXT.index("invoice")
    got = _pii_reason(fake, [*fake.pii_spans, {"start": at, "end": at + 7}])
    assert got["ok"] is False and "invoice" in got["reason"]


@pytest.mark.parametrize("spans", [None, "x", [3]])
def test_pii_without_spans_is_the_wrong_type(fake, spans):
    assert "no spans" in _pii_reason(fake, spans)["reason"]


def test_pii_is_allowed_a_cold_model_load(fake, monkeypatch):
    fake.delay["pii"] = 0.3
    assert sp.LIMIT_S["pii"] >= 120 and by_lane(sp.run_once(fake.url))["pii"]["ok"] is True


def test_an_empty_answer_fails(fake):
    fake.answers["svg"] = "  "
    assert by_lane(sp.run_once(fake.url))["svg"]["reason"] == "empty answer"


def test_an_image_that_does_not_decode_fails(fake):
    fake.png = b"not a png at all, just bytes that are long enough to pass a size check"
    assert "PNG" in by_lane(sp.run_once(fake.url))["image"]["reason"]


def test_an_image_job_that_never_finishes_times_out(fake, monkeypatch):
    fake.states = ["running"]
    monkeypatch.setitem(sp.LIMIT_S, "image", 0.3)
    r = by_lane(sp.run_once(fake.url))["image"]
    assert r["ok"] is False and r["reason"] == "timeout"


def test_a_slow_call_past_its_limit_is_a_timeout_and_only_that_lane(fake, monkeypatch):
    fake.delay["svg"] = 2.5
    monkeypatch.setitem(sp.LIMIT_S, "svg", 0.3)
    monkeypatch.setattr(sp, "check_svg", lambda t: None)
    got = by_lane(sp.run_once(fake.url))
    assert got["svg"]["reason"] == "timeout" and got["code"]["ok"]


def test_a_tool_the_server_does_not_list_is_no_route_and_a_tool_error_is_a_failure(fake):
    fake.tools = ["web", "code", "local_complete"]
    got = by_lane(sp.run_once(fake.url))
    assert got["svg"]["reason"] == "no route" and got["image"]["reason"] == "no route" and got["web"]["ok"]


def test_an_unreachable_server_fails_every_lane(monkeypatch):
    got = sp.run_once("http://127.0.0.1:9/mcp")
    assert len(got) == len(sp.LANES) and not any(r["ok"] for r in got)
    assert all(r["reason"].startswith("unreachable") for r in got)


def test_the_report_counts_windows_names_the_last_failure_and_an_hour_long_outage():
    now = 1_000_000.0
    rows = [{"lane": "svg", "at": now - 7200 + 600 * i, "seconds": 1.0, "ok": i < 2, "reason": "" if i < 2 else "boom"} for i in range(12)]
    rows += [{"lane": "web", "at": now - 60, "seconds": 1.0, "ok": True, "reason": ""}]
    rep = sp.report(rows, now)
    assert rep["svg"]["outage"] is True and rep["svg"]["last_failure"]["reason"] == "boom"
    assert rep["svg"]["windows"]["1h"] == (0, 6) and rep["svg"]["windows"]["24h"] == (2, 12)
    assert rep["web"]["outage"] is False and rep["web"]["last_failure"] is None
    assert rep["code"]["windows"]["7d"] == (0, 0) and rep["code"]["outage"] is False
    assert "FAILING OVER AN HOUR" in "\n".join(sp.lines(rep, now))
    short = [{"lane": "svg", "at": now - 600, "seconds": 1.0, "ok": False, "reason": "x"}]
    assert sp.report(short, now)["svg"]["outage"] is False


def test_a_lane_goes_red_then_green_again_in_the_rows(fake, tmp_path):
    rows = tmp_path / "rows.jsonl"
    sp.append(rows, sp.run_once(fake.url))
    fake.answers["svg"] = "broken"
    sp.append(rows, sp.run_once(fake.url))
    fake.answers["svg"] = GOOD_SVG
    sp.append(rows, sp.run_once(fake.url))
    svg = [r["ok"] for r in sp.load(rows) if r["lane"] == "svg"]
    code = [r["ok"] for r in sp.load(rows) if r["lane"] == "code"]
    assert svg == [True, False, True] and code == [True, True, True]


def test_shipping_sends_only_rows_the_server_has_not_got_and_keeps_them_on_failure(fake, tmp_path):
    rows = tmp_path / "rows.jsonl"
    sp.append(rows, sp.run_once(fake.url))
    assert sp.ship(fake.url, rows) == len(sp.LANES) and len(fake.shipped) == len(sp.LANES)
    assert sp.ship(fake.url, rows) == 0
    sp.append(rows, sp.run_once(fake.url))
    fake.ship_fails = True
    with pytest.raises(sp.Failed):
        sp.ship(fake.url, rows)
    fake.ship_fails = False
    assert sp.ship(fake.url, rows) == len(sp.LANES) and len(fake.shipped) == 2 * len(sp.LANES)


def test_the_server_tool_keeps_only_well_formed_rows_of_known_lanes(tmp_path, monkeypatch):
    from harness import mcp_server, paths
    monkeypatch.setenv(paths.ENV_VAR, str(tmp_path))
    good = {"lane": "svg", "at": 1.0, "seconds": 2.0, "ok": False, "reason": "x" * 999}
    assert mcp_server.serving_rows([good, {"lane": "video", "at": 1, "seconds": 1, "ok": True}, {"lane": "svg"}, "junk"]) == 1
    got = sp.load(sp.shipped_path())
    assert len(got) == 1 and len(got[0]["reason"]) == sp.REASON_CHARS
    assert sp.shipped_path().parent == tmp_path / "serving"


def test_soh_serving_reads_the_rows_file(tmp_path, capsys):
    from harness import cli
    rows = tmp_path / "rows.jsonl"
    sp.append(rows, [{"lane": "svg", "at": time.time(), "seconds": 1.0, "ok": False, "reason": "boom"}])
    assert cli.main(["serving", "--rows", str(rows)]) == 0
    out = capsys.readouterr()
    assert "boom" in out.out + out.err


def test_a_lane_failing_over_an_hour_is_an_outage_the_alert_policy_holds(tmp_path, monkeypatch):
    from harness import alert_policy, needs_you, paths
    monkeypatch.setenv(paths.ENV_VAR, str(tmp_path))
    now = 1_000_000.0
    sp.append(sp.shipped_path(), [{"lane": "svg", "at": now - 4000 + 300 * i, "seconds": 1.0, "ok": False, "reason": "boom"} for i in range(12)]
              + [{"lane": "web", "at": now - 300, "seconds": 1.0, "ok": False, "reason": "new"}])
    stops = {"serving": needs_you.read_serving(now)}
    got = needs_you._serving({"stops": stops})
    assert [c["key"] for c in got] == ["serving-failing"] and "svg: boom" in got[0]["why"] and "web" not in got[0]["why"]
    assert got[0]["since"] == now - 4000
    assert alert_policy.outage("needs-you", needs_you.SERVICE + "serving-failing") == "serving"
    assert needs_you._serving({"stops": {"serving": {"rows": []}}}) == []


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/commands/serving.py:cmd_serving:none-message")
def test_soh_serving_says_no_rows_only_when_there_are_none_and_not_when_every_lane_fails(tmp_path, capsys):
    from harness import cli
    empty, failing = tmp_path / "empty.jsonl", tmp_path / "failing.jsonl"
    empty.write_text("", encoding="utf-8")
    sp.append(failing, [{"lane": lane, "at": time.time(), "seconds": 1.0, "ok": False, "reason": "boom"} for lane in sp.LANES])
    assert cli.main(["serving", "--rows", str(empty)]) == 0
    out = capsys.readouterr()
    assert "no probe rows" in out.out + out.err
    assert cli.main(["serving", "--rows", str(failing)]) == 0
    out = capsys.readouterr()
    assert "no probe rows" not in out.out + out.err and "boom" in out.out + out.err


@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="harness/serving_probe.py:Client._post:urlopen")
def test_a_probe_pass_posts_only_to_the_one_url_it_was_given(fake, monkeypatch):
    import urllib.request
    seen = []
    real = urllib.request.urlopen

    def spy(req, *a, **kw):
        seen.append((req.full_url, req.get_method()))
        return real(req, *a, **kw)
    monkeypatch.setattr(urllib.request, "urlopen", spy)
    monkeypatch.setattr(sp, "CURL", "/nonexistent/curl")
    sp.run_once(fake.url)
    assert seen and set(seen) == {(fake.url, "POST")}


def test_the_ocr_call_sends_a_decodable_png_of_the_planted_word_and_reads_it_back_loosely(fake):
    fake.answers["ocr"] = "  o p-e.n \n"
    assert by_lane(sp.run_once(fake.url))["ocr"]["ok"] is True
    sp.check_png(base64.b64decode(fake.ocr_images[0]))
    assert sp.ocr_png().startswith(sp.PNG) and sp.ocr_png() != sp.ocr_png("PEN")


@pytest.mark.usefixtures("real_ocr")
def test_the_planted_image_is_legible_to_the_real_reader(tmp_path):
    from harness.checks import ocr
    img = tmp_path / "planted.png"
    img.write_bytes(sp.ocr_png())
    sp.check_ocr(" ".join(ocr.read(img)))


def test_the_agent_lane_is_asked_of_agent_run_with_the_two_files_and_a_sentence_with_the_sum_passes(fake, monkeypatch):
    seen, orig = [], Fake.call
    monkeypatch.setattr(Fake, "call", lambda self, name, args: (seen.append((name, args)), orig(self, name, args))[1])
    fake.answers["agent"] = "The sum is 42."
    assert by_lane(sp.run_once(fake.url))["agent"]["ok"] is True
    assert [a for n, a in seen if n == "agent_run"] == [{"task": sp.AGENT_PROMPT, "files": {"a.txt": "17", "b.txt": "25"}}]
    assert not [a for n, a in seen if n == "local_complete" and a.get("lane") == "agent"]


def test_a_right_answer_with_no_read_file_call_fails_the_agent_lane(fake):
    fake.agent_reads = False
    r = by_lane(sp.run_once(fake.url))["agent"]
    assert r["ok"] is False and "read_file" in r["reason"]
