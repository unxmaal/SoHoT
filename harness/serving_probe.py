"""Serving probe: one small real MCP call per active lane from outside, a row per call, per-lane uptime (#2320)."""
from __future__ import annotations

import argparse
import ast
import base64
import errno
import hashlib
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

#: harness.purpose.CALLER_HEADER and SMOKE, copied: this file runs alone on the probe machine. #2345.
CALLER_HEADER = "x-sohot-purpose"
SMOKE = "smoke"

#: The active lanes, in report order.
LANES = ("image", "code", "web", "svg", "agent", "ocr", "pii", "repo", "extract")
#: The serving machine's tool that names its parked lanes; an older server lacks it and every lane is probed. #2465.
PARKED_TOOL = "serving_parked"
#: The MCP tool a lane is served through; a lane absent here has no route.
TOOL = {"image": "image", "code": "code", "web": "web", "svg": "svg", "agent": "agent_run", "extract": "local_complete", "ocr": "ocr", "pii": "pii", "repo": "local_complete"}
#: Seconds a lane's call may take, image counting its queue wait.
LIMIT_S = {"image": 900.0, "code": 180.0, "web": 240.0, "svg": 180.0, "agent": 360.0, "extract": 180.0, "ocr": 300.0, "pii": 300.0, "repo": 600.0}
POLL_S = 5.0
#: Seconds between image attempts: its job queues like a client's and preempts batch work. #2322.
IMAGE_EVERY_S = 3600.0
STATE_FILE = "state.json"
WINDOWS = (("1h", 3600.0), ("24h", 86400.0), ("7d", 7 * 86400.0))
#: A lane failing this long is an outage.
OUTAGE_S = 3600.0
SHIP_BATCH = 500
SHIP_TOOL = "serving_rows"
REASON_CHARS = 300
#: What a content failure's row keeps beside its reason, each capped: the answer, who served it, the word planted. #2404.
EVIDENCE_CHARS = {"answer": 500, "served": 200, "planted": 100}
#: Hex characters of this file's digest a row carries, so the serving machine can tell a probe copy that has fallen behind. #2409.
DIGEST_CHARS = 16
REFRESH_STEP = "scripts/serving-probe-install.sh --refresh"
PING_S = 5.0
BLOCKED = ("blocked by macOS Local Network privacy (errno %d, host answers ping): run the probe as a LaunchDaemon (sudo scripts/serving-probe-install.sh), "
           "or as admin set AllowedEthernetLocalNetworkAddresses and AllowedWiFiLocalNetworkAddresses defaults and restart (Apple TN3179)")
PNG = b"\x89PNG\r\n\x1a\n"
OCR_WORD = "OPEN"
_GLYPHS = {"O": (".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
           "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
           "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
           "N": ("#...#", "##..#", "##..#", "#.#.#", "#..##", "#..##", "#...#")}
EXTRACT_PROMPT = 'Extract the person and the city from this text as JSON with keys "person" and "city", JSON only: "Ana moved to Lisbon in 2019."'
AGENT_PROMPT = "The scratch directory holds a.txt and b.txt, each a number. Read both and reply with their sum as a number only."
AGENT_FILES = {"a.txt": "17", "b.txt": "25"}
AGENT_ANSWER = "42"
PII_TEXT = "Maria Testwell wrote to maria.testwell@example.com about the invoice."
PII_PLANTED = ("Maria Testwell", "maria.testwell@example.com")
REPO_FILES = {"calc.py": "def add(a, b):\n    return a - b\n",
              "test_calc.py": "from calc import add\n\nassert add(2, 3) == 5\nprint(\"ok\")\n"}
REPO_TASK = "The test fails: add returns the wrong value. Fix the bug.\n\n" + "\n\n".join(
    "File %s:\n```\n%s```" % (name, body) for name, body in REPO_FILES.items())
REPO_STEP_S = 30.0


class Failed(Exception):
    def __init__(self, *args, evidence: dict | None = None):
        super().__init__(*args)
        self.evidence = evidence or {}


class Client:
    """A minimal MCP streamable-HTTP client: initialize, then JSON-RPC calls; stdlib only."""

    def __init__(self, url: str):
        self.url, self.sid, self.n = url, None, 0

    def _post(self, body: dict, timeout: float):
        head = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                CALLER_HEADER: SMOKE}
        if self.sid:
            head["Mcp-Session-Id"] = self.sid
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=head, method="POST")
        with urllib.request.urlopen(req, timeout=max(1.0, timeout)) as r:
            self.sid = r.headers.get("Mcp-Session-Id") or self.sid
            return r.headers.get("Content-Type", ""), r.read().decode("utf-8", "replace")

    def rpc(self, method: str, params: dict, timeout: float) -> dict:
        self.n += 1
        kind, text = self._post({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}, timeout)
        if "event-stream" in kind:
            datas = [ln[5:].strip() for ln in text.splitlines() if ln.startswith("data:")]
            msgs = [json.loads(d) for d in datas if d]
            got = next((m for m in msgs if m.get("id") == self.n), None)
        else:
            got = json.loads(text)
        if got is None:
            raise Failed("no answer to " + method)
        if "error" in got:
            raise Failed(str(got["error"].get("message", got["error"])))
        return got["result"]

    def open(self, timeout: float) -> list:
        self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                "clientInfo": {"name": "serving-probe", "version": "1"}}, timeout)
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout)
        return [t["name"] for t in self.rpc("tools/list", {}, timeout).get("tools", [])]

    def call(self, tool: str, args: dict, timeout: float) -> dict:
        got = self.rpc("tools/call", {"name": tool, "arguments": args}, timeout)
        if got.get("isError"):
            raise Failed("tool error: " + _text(got)[:REASON_CHARS])
        return got


def answers_ping(host: str) -> bool:
    """True when HOST answers one ping; used only to tell a host that is down from one this machine may not reach."""
    exe = shutil.which("ping") or "/sbin/ping"
    try:
        return subprocess.run([exe, "-c", "1", host], capture_output=True, timeout=PING_S).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def why(exc: BaseException, url: str) -> str:
    """The reason a call to URL failed: a timeout, macOS Local Network privacy blocking a host that is up, or unreachable."""
    if isinstance(exc, TimeoutError) or "timed out" in str(exc):
        return "timeout"
    code = getattr(exc, "errno", None) or getattr(getattr(exc, "reason", None), "errno", None)
    if code == errno.EHOSTUNREACH and answers_ping(urlsplit(url).hostname or ""):
        return BLOCKED % code
    return "unreachable: %s" % exc


def _text(result: dict) -> str:
    return "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")


def _unfence(s: str) -> str:
    s = s.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1].rsplit("```", 1)[0]
    return s.strip()


def check_svg(text: str) -> None:
    root = ET.fromstring(_unfence(text))
    if not root.tag.endswith("svg"):
        raise Failed("wrong type: the document is <%s>, not svg" % root.tag)


def check_web(text: str) -> None:
    low = text.lower()
    if "<html" not in low or "</html>" not in low or "<body" not in low:
        raise Failed("wrong type: not an html page")


def check_code(text: str) -> None:
    if not any(isinstance(n, ast.FunctionDef) for n in ast.walk(ast.parse(_unfence(text)))):
        raise Failed("wrong type: parses but defines no function")


def check_extract(text: str) -> None:
    got = json.loads(_unfence(text))
    missing = [k for k in ("person", "city") if not isinstance(got, dict) or not str(got.get(k) or "").strip()]
    if missing:
        raise Failed("wrong type: JSON lacks " + ", ".join(missing))


def check_agent(text: str) -> None:
    if not re.search(r"(?<![\d.,])%s(?!\d|[.,]\d)" % AGENT_ANSWER, text):
        raise Failed("wrong type: the answer is not %s" % AGENT_ANSWER)


def check_pii(got: dict) -> None:
    spans = (got.get("structuredContent") or json.loads(_text(got))).get("spans")
    if not isinstance(spans, list) or not all(isinstance(s, dict) and isinstance(s.get("start"), int) and isinstance(s.get("end"), int) for s in spans):
        raise Failed("wrong type: no spans")
    hit = {i for s in spans for i in range(s["start"], s["end"]) if 0 <= i < len(PII_TEXT) and PII_TEXT[i] != " "}
    planted = {p: {i for i in range(PII_TEXT.index(p), PII_TEXT.index(p) + len(p)) if PII_TEXT[i] != " "} for p in PII_PLANTED}
    lost = [p for p, chars in planted.items() if not chars <= hit]
    extra = "".join(PII_TEXT[i] for i in sorted(hit - set().union(*planted.values())))
    if lost or extra:
        raise Failed("wrong type: pii spans missed %s, marked extra %r" % (lost or "nothing", extra))


def _diff_of(text: str) -> str:
    lines = _unfence(text).splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.startswith(("diff --git", "--- "))), None)
    if start is None:
        raise Failed("wrong type: no unified diff")
    return "\n".join(ln for ln in lines[start:] if not ln.startswith("```")) + "\n"


def check_repo(text: str) -> None:
    try:
        _check_repo(_diff_of(text))
    except subprocess.TimeoutExpired as exc:
        raise Failed("wrong type: %s ran past %gs" % (exc.cmd[0], REPO_STEP_S))


def _check_repo(diff: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        for name, body in REPO_FILES.items():
            Path(tmp, name).write_text(body, encoding="utf-8")
        Path(tmp, "fix.diff").write_text(diff, encoding="utf-8")
        apply = ["git", "apply", "fix.diff"] if shutil.which("git") else ["patch", "-p1", "-i", "fix.diff"]
        done = subprocess.run(apply, cwd=tmp, capture_output=True, text=True, timeout=REPO_STEP_S)
        if done.returncode:
            raise Failed("wrong type: the diff does not apply: " + (done.stderr or done.stdout).strip()[:120])
        done = subprocess.run([sys.executable, "test_calc.py"], cwd=tmp, capture_output=True, text=True, timeout=REPO_STEP_S)
        if done.returncode:
            raise Failed("the diff applies but the test still fails: " + done.stderr.strip()[-120:])


def check_png(data: bytes) -> None:
    if not data.startswith(PNG) or len(data) < 33:
        raise Failed("wrong type: not a PNG")
    w, h = struct.unpack(">II", data[16:24])
    if not w or not h:
        raise Failed("wrong type: PNG of no size")


def served_by(got: dict) -> str:
    """Who answered, as the tool's structured result names it ("" when it names none). #2404."""
    shown = got.get("structuredContent") or {}
    return " ".join("%s=%s" % (k, shown[k]) for k in ("spec", "model", "engine", "route", "runtime") if shown.get(k))


def evidence(answer: str, served: str = "", planted: str = "") -> dict:
    """The capped fields a content failure's row carries; a field with nothing to say is left out. #2404."""
    got = {"answer": answer, "served": served, "planted": planted}
    return {k: got[k][:n] for k, n in EVIDENCE_CHARS.items() if got[k]}


def check_ocr(text: str) -> None:
    if OCR_WORD not in "".join(ch for ch in text.upper() if ch.isalnum()):
        raise Failed("wrong type: the answer lacks the planted word %s" % OCR_WORD)


def ocr_png(word: str = OCR_WORD) -> bytes:
    """A grey PNG of `word` in block letters, black on white, drawn here so the probe needs no imaging library."""
    scale, margin = 8, 24
    width = (5 * len(word) + len(word) - 1) * scale + 2 * margin
    height = 7 * scale + 2 * margin
    rows = []
    for y in range(height):
        line = bytearray(b"\xff" * width)
        gy = (y - margin) // scale
        if 0 <= y - margin and 0 <= gy < 7:
            for i, ch in enumerate(word):
                for gx, cell in enumerate(_GLYPHS[ch][gy]):
                    if cell == "#":
                        x0 = margin + (i * 6 + gx) * scale
                        line[x0:x0 + scale] = b"\x00" * scale
        rows.append(b"\x00" + bytes(line))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")


def _image(c: Client, deadline: float) -> None:
    left = lambda: deadline - time.monotonic()  # noqa: E731
    job = c.call("image", {"prompt": "a red apple on a white table", "width": 256, "height": 256}, left())
    info = job.get("structuredContent") or json.loads(_text(job))
    while True:
        state = c.call("job_status", {"job": info["job"]}, left()).get("structuredContent", {}).get("state")
        if state == "done":
            break
        if state in ("failed", "unknown"):
            raise Failed("image job " + state)
        if left() <= POLL_S:
            raise TimeoutError("image job still %s" % state)
        time.sleep(POLL_S)
    blobs = [c_["data"] for c_ in c.call("job_result", {"job": info["job"]}, left()).get("content", []) if c_.get("type") == "image"]
    if not blobs:
        raise Failed("wrong type: job_result holds no image")
    check_png(base64.b64decode(blobs[0]))


def _text_lane(lane: str, c: Client, deadline: float) -> None:
    served, planted = "", ""
    if lane == "pii":
        got = c.call("pii", {"text": PII_TEXT}, deadline - time.monotonic())
        try:
            return check_pii(got)
        except Failed as exc:
            exc.evidence = evidence(json.dumps((got.get("structuredContent") or {}).get("spans")), served_by(got), " | ".join(PII_PLANTED))
            raise
    if lane == "extract":
        got = c.call("local_complete", {"prompt": EXTRACT_PROMPT, "lane": "extract", "max_tokens": 100}, deadline - time.monotonic())
        text = (got.get("structuredContent") or {}).get("text") or _text(got)
    elif lane == "agent":
        got = c.call("agent_run", {"task": AGENT_PROMPT, "files": AGENT_FILES}, deadline - time.monotonic())
        run = got.get("structuredContent") or json.loads(_text(got))
        text, planted = str(run.get("answer") or ""), AGENT_ANSWER
        if not any(t.get("tool") == "read_file" for t in run.get("transcript") or [] if isinstance(t, dict)):
            raise Failed("wrong type: the answer came without a read_file call", evidence=evidence(text, served_by(got), planted))
    elif lane == "ocr":
        got = c.call("ocr", {"image": base64.b64encode(ocr_png()).decode()}, deadline - time.monotonic())
        text, planted = _text(got), OCR_WORD
    elif lane == "repo":
        got = c.call("local_complete", {"prompt": REPO_TASK, "lane": "repo", "max_tokens": 6000}, deadline - time.monotonic())
        text = (got.get("structuredContent") or {}).get("text") or _text(got)
    else:
        prompt = {"svg": "A red circle on a white square.", "web": "A page with the heading Hello.",
                  "code": "A Python function add(a, b) that returns their sum."}[lane]
        got = c.call(lane, {"prompt": prompt}, deadline - time.monotonic())
        text = _text(got)
    served = served_by(got)
    try:
        if not text.strip():
            raise Failed("empty answer")
        {"svg": check_svg, "web": check_web, "code": check_code, "agent": check_agent, "extract": check_extract, "ocr": check_ocr, "repo": check_repo}[lane](text)
    except Failed as exc:
        exc.evidence = exc.evidence or evidence(text, served, planted)
        raise


def probe_lane(lane: str, c: Client, tools: list) -> dict:
    start, t0 = time.time(), time.monotonic()
    reason, shown = "", {}
    try:
        if lane not in TOOL or TOOL[lane] not in tools or (lane == "image" and "job_result" not in tools):
            raise Failed("no route")
        deadline = t0 + LIMIT_S[lane]
        _image(c, deadline) if lane == "image" else _text_lane(lane, c, deadline)
    except (TimeoutError, OSError) as exc:
        reason = why(exc, c.url)
    except (Failed, ValueError, SyntaxError, ET.ParseError, KeyError, TypeError) as exc:
        reason, shown = str(exc) or type(exc).__name__, getattr(exc, "evidence", {})
    return {"lane": lane, "at": start, "seconds": round(time.monotonic() - t0, 2), "ok": not reason, "reason": reason[:REASON_CHARS], **shown}


def image_due(state: Path | None, now: float) -> bool:
    """Whether the image lane is attempted this pass: the last attempt is IMAGE_EVERY_S old, or unknown. #2322."""
    try:
        return now - float(json.loads(state.read_text(encoding="utf-8"))["image_at"]) >= IMAGE_EVERY_S
    except FileNotFoundError:
        return True
    except (AttributeError, OSError, ValueError, KeyError, TypeError):
        return True  # a state nothing can read: attempt, so the lane is never left unprobed


def _attempted(state: Path | None, at: float) -> None:
    if state is not None:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"image_at": at}), encoding="utf-8")


def active_lanes() -> tuple:
    """LANES less the lanes harness.lanes parks; every lane where this file runs alone, without the harness. #2465."""
    try:
        from harness import lanes
    except ImportError:
        return LANES
    return tuple(ln for ln in LANES if not lanes.is_parked(ln))


def parked_by(c: "Client", tools: list) -> set | None:
    """The lanes the serving machine says it parks; None when it cannot say, so every lane is probed."""
    if PARKED_TOOL not in tools:
        return None
    try:
        got = c.call(PARKED_TOOL, {}, 30.0)
        names = (got.get("structuredContent") or {}).get("result")
        return {str(n) for n in (names if names is not None else json.loads(_text(got)))}
    except (OSError, Failed, ValueError, TypeError):
        return None


def run_once(url: str, state: Path | None = None) -> list:
    """One row per lane; image only when due by `state` (always with none), and its attempt recorded there. #2322."""
    now = time.time()
    lanes = tuple(ln for ln in LANES if ln != "image" or state is None or image_due(state, now))
    c = Client(url)
    try:
        tools = c.open(30.0)
    except (OSError, Failed, ValueError) as exc:
        reason = why(exc, url) if isinstance(exc, OSError) else "unreachable: %s" % exc
        if "image" in lanes:
            _attempted(state, now)
        return [{"lane": ln, "at": now, "seconds": 0.0, "ok": False, "reason": reason[:REASON_CHARS]} for ln in lanes]
    skip = parked_by(c, tools) or set()
    lanes = tuple(ln for ln in lanes if ln not in skip)
    if "image" in lanes:
        _attempted(state, now)
    return [probe_lane(ln, c, tools) for ln in sorted(lanes, key=lambda ln: ln == "image")]


def digest(path: Path | None = None) -> str:
    """A short digest of the probe file's bytes: the copy that runs and the one deployed agree exactly when it matches. #2409."""
    return hashlib.sha256(Path(path or __file__).read_bytes()).hexdigest()[:DIGEST_CHARS]


def stale(rows: list, current: str) -> str:
    """One line when the newest row that names its probe digest names another than `current`; a row without one is not flagged. #2409."""
    named = [r for r in rows if isinstance(r, dict) and r.get("probe")]
    if not named:
        return ""
    got = str(max(named, key=lambda r: r.get("at", 0))["probe"])
    if got == current:
        return ""
    return "probe copy is stale: its rows carry digest %s, the deployed harness/serving_probe.py is %s; on the probe machine run %s (no sudo)" % (got, current, REFRESH_STEP)


def shipped_path(serving: bool | None = None) -> Path:
    """Where the serving machine keeps the rows shipped to it."""
    from harness import paths
    return paths.serving_dir(serving) / "rows.jsonl"


def append(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))


def load(path: Path) -> list:
    if not path.exists():
        return []
    out = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def ship(url: str, path: Path) -> int:
    """Send the rows the serving machine has not got; the marker moves only when it took them."""
    mark = Path(str(path) + ".shipped")
    done = int(mark.read_text(encoding="utf-8")) if mark.exists() else 0
    rows = load(path)[done:]
    sent = 0
    c = Client(url)
    c.open(30.0)
    while sent < len(rows):
        c.call(SHIP_TOOL, {"rows": rows[sent:sent + SHIP_BATCH]}, 30.0)
        sent += min(SHIP_BATCH, len(rows) - sent)
        mark.write_text(str(done + sent), encoding="utf-8")
    return sent


def report(rows: list, now: float, jobs_during=None) -> dict:
    """Per lane: (passed, total) over each window, the last failure, and when an unbroken run of failures began.

    `jobs_during(row)` names the queue jobs that ran through a failure; its jobs, or why it could not, ride on last_failure. #2392."""
    out = {}
    for lane in active_lanes():
        mine = sorted((r for r in rows if r.get("lane") == lane), key=lambda r: r["at"])
        wins = {}
        for name, span in WINDOWS:
            inside = [r for r in mine if r["at"] >= now - span]
            wins[name] = (sum(1 for r in inside if r["ok"]), len(inside))
        fails = [r for r in mine if not r["ok"]]
        since = None
        for r in reversed(mine):
            if r["ok"]:
                break
            since = r["at"]
        last = dict(fails[-1]) if fails else None
        if last and jobs_during:
            try:
                last["jobs"] = jobs_during(last)
            except Exception as exc:  # noqa: BLE001 - unreadable history is its own answer, never "no job"
                last["jobs_error"] = "%s: %s" % (type(exc).__name__, exc)
        out[lane] = {"windows": wins, "last_failure": last, "failing_since": since,
                     "outage": since is not None and now - since >= OUTAGE_S}
    return out


def lines(rep: dict, now: float, paused: str = "", queued: tuple = ()) -> list:
    """One line per lane; a failing lane in `queued` names `paused`, the queue pause that may be what holds it. #2494."""
    out = []
    for lane, v in rep.items():
        share = "  ".join("%s %s" % (n, "-" if not t else "%.0f%% of %d" % (100.0 * p / t, t)) for n, (p, t) in v["windows"].items())
        last = v["last_failure"]
        why = "" if not last else "  last failure %s ago: %s%s%s" % (_ago(now - last["at"]), last["reason"], _quoted(last), _during(last))
        held = "; queue %s" % paused if paused and lane in queued and last else ""
        out.append("%-8s %s%s%s%s" % (lane, share, why, held, "  FAILING OVER AN HOUR" if v["outage"] else ""))
    return out


def _quoted(last: dict) -> str:
    """What a content failure recorded: the answer in quotes, who served it, the word planted. #2404."""
    bits = ([" answer %r" % last["answer"]] if "answer" in last else []) + [" %s %s" % (k, last[k]) for k in ("served", "planted") if k in last]
    return ";".join([""] + bits) if bits else ""


def _during(last: dict) -> str:
    if "jobs_error" in last:
        return "; job history unreadable (%s)" % last["jobs_error"]
    if "jobs" not in last:
        return ""
    if not last["jobs"]:
        return "; no job running then"
    return "; running then: " + ", ".join(
        "job %s %s (%s to %s)" % (j["id"], j["title"], j["started"][11:16], j["finished"][11:16] or "still running") for j in last["jobs"])


def _ago(s: float) -> str:
    return "%dh%02dm" % (s // 3600, s % 3600 // 60)


def check(url: str) -> int:
    """One call to URL, the way the probe makes it: what the installer asks before it says the probe works."""
    try:
        tools = Client(url).open(30.0)
    except (OSError, Failed, ValueError) as exc:
        print("FAIL " + (why(exc, url) if isinstance(exc, OSError) else "unreachable: %s" % exc))
        return 1
    print("reached %s: %d tools" % (url, len(tools)))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="serving_probe")
    ap.add_argument("verb", choices=("run", "report", "check"))
    ap.add_argument("--url", default="")
    ap.add_argument("--rows", default=str(Path.home() / ".serving-probe" / "rows.jsonl"))
    a = ap.parse_args(argv)
    path = Path(a.rows)
    if a.verb == "report":
        print("\n".join(lines(report(load(path), time.time()), time.time())))
        return 0
    if not a.url:
        print("no MCP url: pass --url", file=sys.stderr)
        return 2
    if a.verb == "check":
        return check(a.url)
    rows = run_once(a.url, path.with_name(STATE_FILE))
    for r in rows:
        r["probe"] = digest()
    append(path, rows)
    print("\n".join("%-8s %s %6.1fs %s" % (r["lane"], "pass" if r["ok"] else "FAIL", r["seconds"], r["reason"]) for r in rows))
    try:
        ship(a.url, path)
    except (OSError, Failed, ValueError) as exc:
        print("not shipped: %s" % exc, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
