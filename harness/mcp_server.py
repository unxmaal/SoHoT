"""SoHoT over MCP: the same `soh`, reachable from the LAN.

A second agent on another machine (its own Claude Code, its own context) asks
this one to draw something. What crosses the network is a tool call; what runs
here is the same command line a local agent would type.

THAT IS THE DESIGN CONSTRAINT. Every media tool shells out to `lh`. The repo's
standing rule is that the CLI and the eval suite run identical commands,
because for a while only the eval knew how to invoke a generator and the
harness could measure something the product did not ship. A third caller obeys
the same rule, and shelling out is how it stays true by construction rather
than by discipline.

local_complete and local_decide (#475) call harness.delegate in-process, because
the caller wants the first-token time and the model that answered; they share
the lane commands' route rather than their argv.

svg, web and code answer directly. image and video go on the shared work
queue (harness/workqueue.py, #353): they return a job id at once, run by priority
then id, one GPU job at a time, while memory pressure is normal, and job_result hands back the file.

    ./scripts/serve-mcp.sh          # 0.0.0.0, no auth, trusted LAN only

The other machine adds one entry pointing at http://<host>.local:8899/mcp
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel

from harness import ask, completion, cuts, delegate, delegations, env, exclusive, local_tools, paths, purpose, workqueue


class JobInfo(BaseModel):
    """What a caller gets back about a queued generation.

    A declared return type, not a bare dict: without one the SDK ships the
    result as JSON inside a text block and structured_content comes back None,
    leaving an agent to parse a string to learn whether its image is ready.

    The optional fields are optional in the honest sense. `ahead` means nothing
    once a job is running, and `path` does not exist until it is done.
    """
    job: str
    kind: str
    state: str                       # queued | running | done | failed | unknown
    seconds: float = 0.0
    #: Jobs in front of this one, and what is currently holding the machine, so
    #: a wait is attributable rather than mysterious.
    ahead: int | None = None
    waiting_for: str | None = None
    #: Where the artifact landed. It stays on the serving machine.
    path: str | None = None
    error: str | None = None

# Artifacts stay on this machine and are downloaded when wanted, so the path is
# what a tool result carries rather than the bytes. Under the ONE output root,
# in its own subdirectory: a caller should be able to tell what a remote agent
# asked for from what someone typed here.
#: None means paths.outputs()/mcp, resolved per call so LOCALHARNESS_HOME is read when used.
OUTDIR: Path | None = None
#: This interpreter, not `lh` on PATH, which runs whatever checkout installed it. #290.
LH = [sys.executable, "-m", "harness.cli"]
DEFAULT_TIMEOUT = 300.0
#: Under launchd's 20 s exit timeout; without a bound uvicorn waits on a client's GET stream forever. #1155.
SHUTDOWN_GRACE_S = 10.0

class _Server(MCPServer):
    """An MCPServer whose tool calls carry the purpose their caller's header names, so the serving probe's are not work. #2322."""

    async def call_tool(self, name, arguments, context=None):
        try:
            claim = purpose.of_caller(context.request_context.request.headers.get(purpose.CALLER_HEADER))
        except (AttributeError, ValueError):
            claim = ""
        with purpose.using(claim) if claim else nullcontext():
            return await super().call_tool(name, arguments, context)


SERVER = _Server(
    name="SoHoT",
    instructions=(
        "Local media generation on Apple Silicon. svg, web and code answer "
        "directly, in seconds once the model is loaded. image and video go on this machine's work queue and "
        "return a job id at once: jobs run by priority then id, one GPU job at a time with "
        "all-hosted evals beside it in free cloud slots, and wait while the "
        "machine is short of memory. Poll job_status; when it is "
        "done, job_result returns the file itself. local_complete and "
        "local_decide hand a text subtask to this machine's adopted local "
        "model and answer directly. lane_feed, or the resource "
        "soh://lanes/{lane}, reads one lane's discovery findings."),
)


def _verb(argv: list[str]) -> str:
    return argv[len(LH)] if len(argv) > len(LH) else "(no verb)"


def run_lh(argv: list[str], timeout: float = DEFAULT_TIMEOUT) -> str:
    """Run `lh` and return stdout, or raise with what it said on stderr."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           env=_child_env())
    except subprocess.TimeoutExpired as exc:
        cuts.cut("harness/mcp_server.py:DEFAULT_TIMEOUT", f"soh {_verb(argv)} timed out", value=timeout, kept=0, dropped=1)
        raise ToolError(f"soh {_verb(argv)} timed out after {timeout:g}s; a cold model load "
                        f"or a long reasoning reply can take longer") from exc
    if r.returncode != 0:
        # ToolError, or the SDK hides the message from the caller. #477.
        raise ToolError(_failure(r, _verb(argv)))
    return r.stdout.strip()


def _failure(r, verb: str) -> str:
    """What a failed `lh` said: the tail of stderr past its warning lines, else stdout, else its exit code. #2401."""
    said = [ln for ln in (r.stderr or "").strip().splitlines() if ln.strip() and not ln.startswith("warning:")]
    return "\n".join(said).strip()[-600:] or (r.stdout or "").strip()[:600] or f"{verb} exited {r.returncode}"


def _child_env() -> dict:
    import os
    child = dict(os.environ)
    child[purpose.ENV] = purpose.current() or child.get(purpose.ENV, "")
    # The server may itself be started by launchd with nothing sourced, and an
    # unset HF_HOME sends huggingface_hub to ~/.cache to re-download weights
    # that are already on the volume.
    env.apply(child)
    return child


def _out(kind: str, suffix: str) -> Path:
    return paths.artifact(kind, suffix, where=OUTDIR or paths.outputs() / "mcp")


SUFFIX = {"svg": ".svg", "web": ".html", "code": ".txt"}


def _text_tool(verb: str, prompt: str, model: str = "") -> str:
    """Run `lh` and return the DOCUMENT, not the path it was written to.

    `lh svg` and `lh web` always write a file and print where it went; only
    `lh code` prints its content. A caller on another machine cannot open a
    path on this one, so every verb is given an explicit -o and the file is
    read back. It stays on disk afterwards, which is what makes a bad result
    inspectable rather than merely reported.
    """
    out = _out(verb, SUFFIX[verb])
    argv = [*LH, verb, prompt, "-o", str(out)]
    if model:
        argv += ["-m", model]
    run_lh(argv)
    if not out.exists():
        raise ToolError(f"soh {verb} exited 0 but wrote nothing to {out}")
    return out.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The cheap lane: a few seconds, straight through the gateway, no queue needed.
# ---------------------------------------------------------------------------

@SERVER.tool(description=(
    "Write a prompt for whatever engine this machine runs in a lane "
    "(image or video). The caller says what they want; which engine serves it, "
    "and how to command it, is this tool's problem. With no `about`, returns "
    "the engine's prompting guide."))
def prompt(lane: str, about: str = "", model: str = "") -> str:
    """Shells out like every other tool here, so the CLI and the MCP cannot
    disagree about which engine a lane runs."""
    argv = [*LH, "prompt", lane, "--quiet"]
    if about:
        argv.append(about)
    if model:
        argv += ["-m", model]
    return run_lh(argv).strip()


@SERVER.tool(description="Generate an SVG document. Returns the markup.")
def svg(prompt: str, model: str = "") -> str:
    return _text_tool("svg", prompt, model)


@SERVER.tool(description="Generate a self-contained HTML page. Returns the "
                         "document, with all CSS and JS inlined.")
def web(prompt: str, model: str = "") -> str:
    return _text_tool("web", prompt, model)


@SERVER.tool(description="Generate code. Returns the source with no prose "
                         "around it.")
def code(prompt: str, model: str = "") -> str:
    return _text_tool("code", prompt, model)


# ---------------------------------------------------------------------------
# The ocr lane: the text read out of an image, by the lane's adopted reader. #2325.
# ---------------------------------------------------------------------------

_IMAGE_SUFFIX = ((b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"))


def _ocr_image(image: str, ctx) -> Path:
    """The image as a file here: a path on this machine (local callers only), else base64."""
    import base64
    import binascii
    if image.startswith(("/", "~")):
        _from_here(ctx)
        got = Path(image).expanduser()
        if not got.is_file():
            raise ToolError(f"no image at {image}")
        return got
    try:
        data = base64.b64decode(image.split(",", 1)[-1], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ToolError("`image` is an absolute path on this machine or the image's bytes in base64") from exc
    suffix = next((s for magic, s in _IMAGE_SUFFIX if data.startswith(magic)), None)
    if suffix is None:
        raise ToolError("`image` is not a PNG or JPEG")
    got = _out("ocr", suffix)
    got.write_bytes(data)
    return got


def _ocr_runtime(out: Path) -> str:
    """device:attn:dtype that answered, from the receipt hf-task wrote beside the output ("" when there is none, "unreadable" when it cannot be read). #2421."""
    import json

    from harness import hf_task
    path = Path(hf_task.runtime_path(out))
    if not path.exists():
        return ""
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unreadable"
    return ":".join(str(got.get(k) or "?") for k in ("device", "attn", "dtype")) if isinstance(got, dict) and got else ""


#: Where the served hf-ocr route reads: MPS misreads PaddleOCR-VL on about 0.7% of calls, CPU on none. #2421.
OCR_SERVED_DEVICE = "cpu"


def _served_spec(spec: str) -> str:
    """The spec with the served device when it is an hf-ocr spec that names none."""
    head, _, options = spec.partition(",")
    if not head.startswith("hf-ocr:") or any(o.strip().startswith("device=") for o in options.split(",")):
        return spec
    return f"{spec},device={OCR_SERVED_DEVICE}"


def _ocr_engine(spec: str):
    from harness import engines
    return engines.resolve(spec)


@SERVER.tool(description=(
    "Read the text out of an image with this machine's adopted ocr model. `image` is the "
    "picture's bytes in base64 (PNG or JPEG), or an absolute path on this machine for a "
    "caller running on it. Returns the text read; the model loads on demand."))
def ocr(image: str, model: str = "", ctx: Context | None = None) -> CallToolResult:
    from harness import delegate
    src = _ocr_image(image, ctx)
    try:
        spec = delegate.lane_model("ocr", model or None)
        engine = _ocr_engine(_served_spec(spec))
        out = _out("ocr", engine.output_suffix)
        argv = engine.argv("Read all the text in this image.", out, {"input": str(src)})
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    try:
        with (exclusive.held("ocr", wait_s=DEFAULT_TIMEOUT) if engine.spec.startswith("hf-ocr") else nullcontext()):
            r = subprocess.run(argv, capture_output=True, text=True, timeout=engine.timeout,
                               env=_child_env(), cwd=engine.cwd)
    except exclusive.WaitExpired as exc:
        raise ToolError(f"the machine is busy: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolError(f"{engine.name} timed out after {engine.timeout:g}s") from exc
    except OSError as exc:
        raise ToolError(f"could not launch {engine.name}: {exc}") from exc
    if r.returncode != 0:
        raise ToolError((r.stderr or r.stdout).strip()[-600:] or f"{engine.name} exited {r.returncode}")
    if not out.exists():
        raise ToolError(f"{engine.name} exited 0 but wrote nothing to {out}")
    text = out.read_text(encoding="utf-8").strip()
    return CallToolResult(content=[TextContent(type="text", text=text)],
                          structured_content={"result": text, "spec": spec, "engine": engine.name,
                                              "runtime": _ocr_runtime(out)})


# ---------------------------------------------------------------------------
# Delegation: a text subtask on the lane's adopted model, answered directly. #475.
# ---------------------------------------------------------------------------

class LocalCompletion(BaseModel):
    text: str
    lane: str
    #: What the lane resolved to (alias or repo id); `model` is what answered.
    spec: str
    model: str
    ttft_s: float | None = None
    seconds: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    #: An adopted method's cost: method, base, calls, and for best-of samples and chosen. #581.
    method: dict | None = None
    #: Why `spec` is not the lane's adopted model, when it is not and the reason is on record. #2334.
    fallback: str = ""
    #: Pass to `delegated` with used, edited or discarded. #829.
    call_id: str
    #: How to report what became of the answer, and what happens if you do not. #1158.
    report: str = ""
    #: With `paths`: each file read, as {path, bytes}; the parts it was cut into and the calls made. #1335.
    files: list[dict] | None = None
    parts: int | None = None
    calls: int | None = None
    #: With mode "spans": "spans" or "whole", and the (first, last) line ranges quoted. #1336.
    mode: str | None = None
    spans: list | None = None
    #: With mode "digest": items the check found, kept and added, and whether its planted-failure control was caught. #1690.
    check: dict | None = None


class LocalDecision(BaseModel):
    answers: dict[str, str]
    probabilities: dict[str, dict[str, float]]
    spec: str
    model: str
    ttft_s: float | None = None
    seconds: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    call_id: str
    report: str = ""


class DelegationOutcome(BaseModel):
    call_id: str
    outcome: str
    why: str
    #: The outcome this one replaced, when the call was already recorded.
    previous: str | None = None
    note: str = ""


def _delegated(call, *args, **kw) -> dict:
    try:
        return call(*args, **kw)
    except (ValueError, completion.CompletionError) as exc:
        raise ToolError(str(exc)) from exc


@SERVER.tool(description=(
    "Hand a text subtask to this machine's adopted local model for a lane "
    "(code, web, svg, extract, decide, repo) and get the text back with the model "
    "that answered, time to first token and total seconds. Good for "
    "boilerplate, test scaffolding, summaries and bulk rewriting; it sees only "
    "the prompt you pass. To ask about a long log or tool-output file, do not "
    "paste it: pass `paths` (absolute, on this machine) and `question`, and the "
    "server reads the files itself and returns only the answer (\"none\" when "
    "the files hold none), with each path and its byte count so you can still "
    "Read one. Paths must sit under Claude Code's tool-results or task output, "
    "this machine's SoHoT logs, or a root in SOHOT_ASK_ROOTS; 1 MiB in all. "
    "For a source or doc file you will read but not edit, pass one path, `question` "
    "and mode \"spans\": a local model picks the lines that answer it, each "
    "checked against the file, and you get those lines numbered as Read shows "
    "them (then Read with offset/limit for more), or the whole file when it "
    "doubts. "
    "For a test or CI log, pass `paths` and mode \"digest\" (question optional): you get the "
    "failing tests, error lines, counts and exits, any the model left out added by a check, "
    "and a pointer to the raw file; read that instead of the log. "
    "`lane` defaults to code for a prompt and for spans, and extract for paths; "
    "lane repo answers a task with the files shown as one unified diff. "
    "`system` replaces the lane's own system prompt. "
    "While a batch run holds the machine it answers at once if the model is "
    "already loaded; otherwise a running eval yields at its next case boundary, "
    "or has its case cut past a bounded wait, and it answers then. `thinking` false "
    "turns a hybrid thinking model's reasoning off; left out, the lane is "
    "served as it was measured. max_tokens may go up to the model's served "
    "context less the prompt (8192 when that context is unknown). Report what "
    "became of the answer with `delegated` and the returned call_id."))
def local_complete(prompt: str = "", lane: str = "", system: str | None = None,
                   max_tokens: int | None = None, temperature: float | None = None,
                   thinking: bool | None = None, paths: list[str] | None = None,
                   question: str = "", mode: str = "", ctx: Context | None = None) -> LocalCompletion:
    got = _delegated(local_tools.complete, prompt, lane, system, max_tokens=max_tokens, temperature=temperature,
                     thinking=thinking, paths=paths, question=question, mode=mode, here=lambda: _from_here(ctx))
    got["report"] = delegations.instruction(got["call_id"])
    return LocalCompletion(**{k: got[k] for k in LocalCompletion.model_fields if k in got})


def _from_here(ctx) -> None:
    """Refuse `paths` from another machine: the server binds every interface with no authentication."""
    try:
        request = ctx.request_context.request if ctx is not None else None
    except (AttributeError, ValueError):
        request = None
    if not ask.local_client(request):
        raise ToolError("`paths` are read on the serving machine, so only a caller on it may pass them; "
                        "from another machine, put the material in `prompt`")


@SERVER.tool(description=(
    "Classify with the decide lane's adopted local model. `schema` maps each "
    "snake_case field name to {\"type\": \"enum\", \"choices\": [...], "
    "\"description\": ...} or {\"type\": \"boolean\", \"description\": ...}; "
    "returns the "
    "chosen answer per field and a probability per choice. `context` is the "
    "material to judge. Cheap enough for bulk labelling. Report what became of "
    "the answer with `delegated` and the returned call_id."))
def local_decide(question: str, schema: dict, context: str = "") -> LocalDecision:
    got = _delegated(local_tools.decide, question, schema, context=context)
    got["report"] = delegations.instruction(got["call_id"])
    return LocalDecision(**{k: got[k] for k in LocalDecision.model_fields})


class AgentRun(BaseModel):
    answer: str
    #: One entry per tool call: step, tool, arguments, and the result or the refusal.
    transcript: list[dict]
    model: str
    steps: int
    seconds: float
    #: The scratch directory the files were written to; it stays on the serving machine.
    path: str


AGENT_STEPS = 8
AGENT_SECONDS = 150.0
AGENT_REPLY_TOKENS = 4000
AGENT_RESULT_CHARS = 8000
AGENT_SYSTEM = ("You answer a task about files in a scratch directory. Use list_files and read_file to look at them; "
                "do not guess their contents. When you know the answer, reply with it and no tool call.")


def _agent_route() -> tuple[str, Any]:
    return delegate.route("agent")


def _agent_serving(where, max_tokens: int):
    """The agent call's turn: a client's cuts an eval case, the serving probe's (smoke) waits for it to yield. #2394."""
    kind = delegate.marked()
    return delegate._serving(where, "agent", max_tokens, None, kind == purpose.WORK, kind == purpose.SMOKE)


def _agent_chat(messages: list, where, tools: list, timeout: float):
    return completion.chat(messages, model=where.model, gateway=where.base, tools=tools, timeout=timeout,
                           max_tokens=AGENT_REPLY_TOKENS, sampling=where.sampling or None)


def _agent_tools(box) -> tuple[list, dict]:
    from evals import sandbox
    schemas = {"list_files": sandbox.TOOLS["list_dir"], "read_file": sandbox.TOOLS["read_file"]}
    run = {"list_files": lambda a: box.list_dir(a.get("path") or "."), "read_file": lambda a: box.read_file(a.get("path"))}
    return sandbox.openai_tools(list(schemas), schemas), {n: (schemas[n]["parameters"], run[n]) for n in schemas}


def _agent_call(call: dict, tools: dict) -> tuple[str, dict, str]:
    """(name, arguments, result): a refusal comes back as the result so the model can correct itself."""
    import json

    from evals import sandbox
    fn = call.get("function") or {}
    name = fn.get("name") or ""
    args: dict = {}
    try:
        args = json.loads(fn.get("arguments") or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
        if name not in tools:
            raise sandbox.Refused(f"no such tool: {name}")
        problem = sandbox.schema_problem(tools[name][0], args)
        if problem:
            raise sandbox.Refused(problem)
        result = tools[name][1](args)
        if len(result) > AGENT_RESULT_CHARS:
            cuts.cut("harness/mcp_server.py:AGENT_RESULT_CHARS", "an agent_run tool result cut short",
                     kept=AGENT_RESULT_CHARS, dropped=len(result) - AGENT_RESULT_CHARS)
        return name, args, result[:AGENT_RESULT_CHARS]
    except (sandbox.Refused, ValueError) as exc:
        return name, args, f"refused: {exc}"


@SERVER.tool(description=(
    "Give this machine's adopted agent model a task over a scratch directory and get its answer with "
    "the transcript of the tool calls it made. `files` maps file names to their text; they are written "
    "to a fresh directory on the serving machine, and the model may only list and read them "
    "(list_files, read_file), never leave the directory. Bounded in steps and seconds; "
    "the model is loaded on demand."))
def agent_run(task: str, files: dict[str, str]) -> AgentRun:
    import json
    import shutil

    from evals import sandbox
    if not (task or "").strip():
        raise ToolError("empty task")
    started = time.monotonic()
    root = _out("agent", "")
    root.mkdir()
    box = sandbox.Sandbox(root)
    try:
        for name, text in (files or {}).items():
            box.write_file(name, text)
    except (sandbox.Refused, OSError) as exc:
        shutil.rmtree(root, ignore_errors=True)
        raise ToolError(f"files: {exc}") from exc
    tools, table = _agent_tools(box)
    messages: list = [{"role": "system", "content": AGENT_SYSTEM}, {"role": "user", "content": task}]
    transcript: list = []
    try:
        spec, where = _agent_route()
        with _agent_serving(where, AGENT_REPLY_TOKENS) as turn:
            granted = time.monotonic()  # the wait for the turn is the lease's (serve_lease.WAIT_S), not the run's seconds
            for step in range(1, AGENT_STEPS + 1):
                if step > 1 and time.monotonic() - granted > AGENT_SECONDS:
                    cuts.cut("harness/mcp_server.py:AGENT_SECONDS", "an agent_run stopped without an answer", kept=0, dropped=1)
                    raise ToolError(f"agent run used its {AGENT_SECONDS:g}s; transcript so far: {json.dumps(transcript)}")
                got = _agent_chat(messages, where, tools, turn["timeout"])
                message = got.message or {"content": got.text}
                calls = message.get("tool_calls") or []
                if got.finish == "length":
                    cuts.cut("harness/mcp_server.py:AGENT_REPLY_TOKENS", "an agent_run step cut at its reply budget", kept=0, dropped=1)
                if not calls:
                    return AgentRun(answer=(message.get("content") or "").strip(), transcript=transcript,
                                    model=got.model or where.model, steps=step,
                                    seconds=round(time.monotonic() - started, 3), path=str(root))
                messages.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": calls})
                for i, call in enumerate(calls):
                    name, args, result = _agent_call(call, table)
                    transcript.append({"step": step, "tool": name, "arguments": args, "result": result})
                    messages.append({"role": "tool", "tool_call_id": call.get("id") or f"call_{step}_{i}", "content": result})
        cuts.cut("harness/mcp_server.py:AGENT_STEPS", "an agent_run stopped without an answer", kept=0, dropped=1)
        raise ToolError(f"agent run made {AGENT_STEPS} steps without an answer; transcript: {json.dumps(transcript)}")
    except (delegate.Refused, completion.CompletionError) as exc:
        raise ToolError(str(exc)) from exc


class PiiResult(BaseModel):
    #: The input with each span replaced by [LABEL].
    text: str
    spans: list[dict]
    #: The adopted spec that found them.
    spec: str


@SERVER.tool(description=(
    "Find personal data (names, emails, numbers, addresses) in `text` with this machine's adopted pii model. "
    "Returns the text with each span replaced by [LABEL], and the spans as {start, end, label, text}."))
def pii(text: str, model: str = "") -> PiiResult:
    from harness import adopt, engines, proc, winners
    import json
    spec = model or adopt.serving_default("pii", winners.typed().get("pii", ""))
    try:
        engine = engines.resolve(spec)
        out = _out("pii", ".json")
        argv = engine.argv(text, out, {})
        with exclusive.held(engine.modality):
            r = proc.run(argv, timeout=engine.timeout, stream=engine.stream, cwd=engine.cwd)
    except (ValueError, OSError, subprocess.TimeoutExpired, exclusive.WaitExpired) as exc:
        raise ToolError(f"pii: {exc}") from exc
    if not r.ok or not out.exists():
        raise ToolError(f"pii: {engine.name} exited {r.returncode}: {(r.stderr or '').strip()[-400:]}")
    found = sorted(json.loads(out.read_text(encoding="utf-8")).get("spans", []), key=lambda s: s[0])
    spans = [{"start": int(a), "end": int(b), "label": str(k), "text": text[int(a):int(b)]} for a, b, k in found]
    done, at = [], 0
    for sp in spans:
        if sp["start"] < at:
            continue
        done.append(text[at:sp["start"]] + "[" + sp["label"].upper() + "]")
        at = sp["end"]
    return PiiResult(text="".join(done) + text[at:], spans=spans, spec=spec)


@SERVER.tool(description=(
    "Record what became of a local_complete or local_decide answer: used as-is, "
    "edited, or discarded, with an optional why. `call_id` is the one that "
    "call returned. Recording again overwrites and keeps the earlier outcome in why."))
def delegated(call_id: str, outcome: str, why: str = "") -> DelegationOutcome:
    with delegations.ledger() as conn:
        if conn is None:
            raise ToolError("not recorded: this server cannot write the live store")
        try:
            return DelegationOutcome(**delegations.tell(conn, call_id, outcome, why))
        except (ValueError, delegations.UnknownCall) as exc:
            raise ToolError(str(exc)) from exc


# ---------------------------------------------------------------------------
# A lane's findings for an outside consumer, read-only. #1200.
# ---------------------------------------------------------------------------

def _lane_feed(lane: str, since: int | None = None) -> dict:
    from harness import lane_feed as feed
    try:
        return feed.read(lane, since)
    except (feed.UnknownLane, FileNotFoundError) as exc:
        raise ToolError(str(exc)) from exc


@SERVER.resource("soh://lanes/{lane}", name="lane_feed", mime_type="application/json",
                 description="One lane's served model, every candidate's verdict and reason, the latest "
                             "exams, settled knob decisions and its events, as soh lane-feed --json prints it.")
def lane_resource(lane: str) -> str:
    import json
    return json.dumps(_lane_feed(lane), indent=1, sort_keys=True)


@SERVER.tool(description=(
    "One lane's discovery findings as a versioned document: served and adopted model, every "
    "candidate's current verdict with its reason, the latest exams, settled knob decisions, and "
    "events with a rising id. Pass `since` the `cursor` of your last read to get only newer events. "
    "Read-only; the same document as the resource soh://lanes/{lane}."))
def lane_feed(lane: str, since: int | None = None) -> dict[str, Any]:
    return _lane_feed(lane, since)


@SERVER.tool(description=("Record the serving probe's rows (lane, at, seconds, ok, reason), sent from the machine that probes this one. "
                          "A content failure also carries answer, served and planted, and a row names the digest of the probe file that made it. They go to a file `soh serving` reads, never the store."))
def serving_rows(rows: list[dict]) -> int:
    from harness import serving_probe
    keep = [{"lane": r["lane"], "at": float(r["at"]), "seconds": float(r["seconds"]), "ok": bool(r["ok"]),
             "reason": str(r.get("reason", ""))[:serving_probe.REASON_CHARS],
             **{k: str(r[k])[:n] for k, n in {**serving_probe.EVIDENCE_CHARS, "probe": serving_probe.DIGEST_CHARS}.items() if r.get(k)}}
            for r in rows if isinstance(r, dict) and r.get("lane") in serving_probe.active_lanes() and {"at", "seconds", "ok"} <= set(r)]
    serving_probe.append(serving_probe.shipped_path(), keep)
    return len(keep)


@SERVER.tool(description="The lanes this machine parks; the serving probe leaves them uncalled. Read-only.")
def serving_parked() -> list[str]:
    from harness import lanes
    return [ln for ln in lanes.ALL if lanes.is_parked(ln)]


# ---------------------------------------------------------------------------
# The expensive lanes, on the shared work queue. #353.
# ---------------------------------------------------------------------------

#: Someone waiting on a picture goes ahead of overnight batch work. #361.
INTERACTIVE_PRIORITY = 10


def _queue(kind: str, prompt: str, argv: list[str], out: Path, start: str = "") -> JobInfo:
    try:
        not_before = workqueue.start_at(start)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    job = workqueue.add(argv, title=f"{kind}: {prompt[:80]}", kind=kind,
                        output=str(out), cwd=str(Path(__file__).resolve().parents[1]),
                        priority=INTERACTIVE_PRIORITY, requested_by="mcp",
                        not_before=not_before)
    return _describe(job)


@SERVER.tool(description="Generate an image. Queued on this machine's work "
                         "queue: returns a job id at once. Poll job_status, "
                         "then job_result for the PNG. About 3 s once started. "
                         "`start` 'HH:MM' holds it until then.")
def image(prompt: str, width: int = 512, height: int = 512,
          seed: int = 0, model: str = "", start: str = "") -> JobInfo:
    out = _out("image", ".png")
    argv = [*LH, "image", prompt, "-o", str(out),
            "--width", str(width), "--height", str(height)]
    if seed:
        argv += ["--seed", str(seed)]
    if model:
        argv += ["-m", model]
    return _queue("image", prompt, argv, out, start)


@SERVER.tool(description="Generate a short video clip (MP4). Queued on this "
                         "machine's work queue: returns a job id at once. Poll "
                         "job_status, then job_result for the file. Minutes "
                         "once started. `start` 'HH:MM' holds it until then.")
def video(prompt: str, width: int = 512, height: int = 512, frames: int = 22,
          seed: int = 0, start: str = "") -> JobInfo:
    out = _out("video", ".mp4")
    argv = [*LH, "video", prompt, "-o", str(out), "--width", str(width),
            "--height", str(height), "--frames", str(frames)]
    if seed:
        argv += ["--seed", str(seed)]
    return _queue("video", prompt, argv, out, start)


@SERVER.tool(description="Check a queued job. States: queued, running, done, "
                         "failed. A queued job says what it is waiting for.")
def job_status(job: str) -> JobInfo:
    got = workqueue.get(job)
    if got is None:
        return JobInfo(job=job, kind="", state="unknown", error="no such job")
    return _describe(got)


#: An artifact larger than this is reported by path rather than sent inline.
MAX_INLINE_BYTES = 50 * 1024 * 1024
MIME = {".png": "image/png", ".mp4": "video/mp4", ".wav": "audio/wav"}


@SERVER.tool(description="The finished artifact of a done job: the image "
                         "itself, or the video as an embedded file, so it "
                         "reaches a caller on another machine.")
def job_result(job: str) -> list:
    import base64

    from mcp.server.mcpserver import Image
    from mcp.types import BlobResourceContents, EmbeddedResource, TextContent

    got = workqueue.get(job)
    if got is None or got["state"] != workqueue.DONE:
        state = "unknown" if got is None else _STATE.get(got["state"], got["state"])
        return [TextContent(type="text", text=f"job {job} is {state}; nothing to return yet")]
    path = Path(got.get("output") or "")
    if not path.is_file():
        return [TextContent(type="text", text=f"job {job} finished but {path} is missing")]
    size = path.stat().st_size
    note = TextContent(type="text", text=f"{got['kind']} {path.name}, {size} bytes")
    if size > MAX_INLINE_BYTES:
        return [TextContent(type="text", text=f"{path} is {size} bytes, over the "
                            f"{MAX_INLINE_BYTES} inline limit; it stays on this machine")]
    if path.suffix == ".png":
        return [note, Image(path=path)]
    return [note, EmbeddedResource(type="resource", resource=BlobResourceContents(
        uri=path.resolve().as_uri(), mime_type=MIME.get(path.suffix, "application/octet-stream"),
        blob=base64.b64encode(path.read_bytes()).decode("ascii")))]


_STATE = {workqueue.PENDING: "queued"}


def _describe(job: dict) -> JobInfo:
    info = JobInfo(job=job["id"], kind=job.get("kind", ""),
                   state=_STATE.get(job["state"], job["state"]))
    if job["state"] == workqueue.PENDING:
        everyone = workqueue.jobs()
        line = [j["id"] for j in workqueue.pending()]
        if job["id"] not in line:
            now = workqueue.get(job["id"])
            if now is None or now["state"] != workqueue.PENDING:
                return _describe(now) if now else JobInfo(job=job["id"], kind=info.kind, state="unknown", error="no such job")
        info.ahead = (sum(1 for j in everyone if j["state"] == workqueue.RUNNING)
                      + line.index(job["id"])) if job["id"] in line else None
        running = next((j for j in everyone if j["state"] == workqueue.RUNNING), None)
        if not workqueue.due(job):
            info.waiting_for = f"its start time {job['not_before']}"
        elif running:
            info.waiting_for = running.get("kind") or "a job"
        else:
            ok, why = workqueue.gate()
            info.waiting_for = None if ok else why
            if ok and exclusive.holder().get("kind"):
                info.waiting_for = exclusive.holder().get("kind")
    if job["state"] == workqueue.DONE:
        info.path = job.get("output") or None
    if job["state"] in (workqueue.FAILED, workqueue.PAUSED, workqueue.CANCELLED):
        info.error = job.get("note") or f"exited {job.get('rc')}; log {job.get('log')}"
    return info


async def _status(request, as_json: bool):
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import HTMLResponse, Response

    from harness import status_page
    r = await run_in_threadpool(status_page.cached)
    if as_json:
        return Response(status_page.as_json(r), media_type="application/json")
    from harness import owner_actions
    extra = await run_in_threadpool(owner_actions.panel_for, _peer(request), request.headers, r)
    tok = await run_in_threadpool(owner_actions.token_for, _peer(request), request.headers)
    return HTMLResponse(status_page.page(r, extra=extra, token=tok), headers={"cache-control": "no-store"} if extra else None)


def _peer(request) -> str | None:
    """The connection's own peer address; serve() keeps uvicorn from rewriting it from a header. #2116."""
    return request.client.host if request.client else None


@SERVER.custom_route("/status", methods=["GET"])
async def status_page_route(request):
    """The LAN status page, answered under any Host name. #2075, #2128."""
    return await _status(request, as_json=False)


@SERVER.custom_route("/status.json", methods=["GET"])
async def status_json_route(request):
    return await _status(request, as_json=True)


@SERVER.custom_route("/status/action", methods=["POST"])
async def status_action_route(request):
    """One press of an owner action; who may press is owner_actions.caller. #2116."""
    from urllib.parse import parse_qs

    from starlette.concurrency import run_in_threadpool
    from starlette.responses import HTMLResponse

    from harness import owner_actions, status_page
    body = await request.body()
    form = {} if len(body) > owner_actions.BODY_MAX else {
        k: v[-1] for k, v in parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True).items()}
    r = await run_in_threadpool(status_page.cached)
    code, text = await run_in_threadpool(owner_actions.press, _peer(request), request.headers, form, r)
    return HTMLResponse(text, status_code=code, headers={"cache-control": "no-store"})


@SERVER.custom_route("/status/pick-media/{item}/{pair}/{side}", methods=["GET"])
async def status_pick_media_route(request):
    """One stored output of a waiting blind-picks pair, under a name that says nothing of its model. #2183."""
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import FileResponse, Response

    from harness import owner_picks, store

    def find():
        p = request.path_params
        if not (str(p["item"]).isdigit() and str(p["pair"]).isdigit()):
            return None
        conn = store.open_ro()
        try:
            return owner_picks.media(conn, int(p["item"]), int(p["pair"]), p["side"])
        finally:
            conn.close()
    got = await run_in_threadpool(find)
    if got is None:
        return Response("no such pair", status_code=404)
    return FileResponse(got[0], media_type=got[1], headers={"cache-control": "no-store", "content-disposition": "inline"})


def transport_security(host: str, port: int, extra=()):
    """Who is allowed to name this server in a Host header.

    MCP 2.x enables DNS-rebinding protection with an EMPTY allowlist, so
    binding 0.0.0.0 is not enough: a request carrying `Host: <host>.local:8899`
    is refused before it reaches a tool, and the error says nothing useful.

    The protection STAYS ON. "No LAN auth, this network is trusted" is a decision
    about who can reach the port, and DNS rebinding does not need the port to
    be reachable from outside -- it needs someone on the LAN to open a web
    page, and then their browser makes the request. Different threat, so it
    keeps its guard and gets an allowlist instead.
    """
    from mcp.server.transport_security import TransportSecuritySettings

    names = ["localhost", "127.0.0.1", "[::1]", _local_hostname(), *extra]
    if host not in ("0.0.0.0", "::", ""):
        names.append(host)
    allowed = []
    # httpx, Node and curl lowercase the host they send; mcp matches exactly
    for name in dict.fromkeys(n for m in names if m for n in (m, m.lower())):
        allowed += [f"{name}:{port}", name]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed,
        allowed_origins=[f"http://{n}" for n in allowed])


def _local_hostname() -> str:
    import socket
    import subprocess
    try:
        with cuts.timeout("harness/mcp_server.py:_local_hostname->subprocess.run(timeout)", "scutil LocalHostName"):
            name = subprocess.run(["scutil", "--get", "LocalHostName"],
                                  capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        name = ""
    return f"{name}.local" if name else socket.gethostname()


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(prog="soh-mcp")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--allow", action="append", default=[],
                    help="another hostname clients may use, e.g. an IP or the "
                         "Studio's name")
    ap.add_argument("--transport", default="streamable-http",
                    choices=["streamable-http", "stdio", "sse"])
    ap.add_argument("--shutdown-grace", type=float, default=SHUTDOWN_GRACE_S,
                    help="seconds a stopping server waits for open client streams")
    a = ap.parse_args()
    from harness import purpose, store
    purpose.set_process(purpose.WORK)
    store.pool_service()
    if a.transport == "stdio":
        SERVER.run(transport="stdio")
        return
    if a.transport == "sse":
        SERVER.run(transport="sse", host=a.host, port=a.port,
                   transport_security=transport_security(a.host, a.port, a.allow))
        return
    serve(a.host, a.port, a.allow, a.shutdown_grace)


def serve(host: str, port: int, allow=(), grace: float = SHUTDOWN_GRACE_S) -> None:
    """streamable-http under a uvicorn that stops within `grace` and first stops stale servers on its port."""
    import uvicorn

    guard = transport_security(host, port, allow)
    app = SERVER.streamable_http_app(transport_security=guard, host=host)
    config = uvicorn.Config(app, host=host, port=port, log_level=SERVER.settings.log_level.lower(),
                            timeout_graceful_shutdown=max(1, round(grace)), proxy_headers=False)
    socks = listen_sockets(host, port)
    for line in stale_report(port, pid=os.getpid()):
        print(line, file=sys.stderr, flush=True)
    from harness import paths, status_page
    if paths.home() == paths.DEFAULT_HOME:
        threading.Thread(target=status_page.warm, name="status-warm", daemon=True).start()
    uvicorn.Server(config).run(sockets=socks)


#: A wildcard or loopback host listens on both stacks, so a client whose localhost is ::1 connects. #1555.
OTHER_STACK = {"0.0.0.0": "::", "": "::", "::": "0.0.0.0", "127.0.0.1": "::1", "localhost": "::1", "::1": "127.0.0.1"}


def listen_sockets(host: str, port: int) -> list:
    """One bound socket per stack for `host`; the second stack is skipped, with a line saying so, where it cannot bind."""
    first = _bound("127.0.0.1" if host == "localhost" else (host or "0.0.0.0"), port)
    socks = [first]
    other = OTHER_STACK.get(host)
    if other:
        try:
            socks.append(_bound(other, first.getsockname()[1]))
        except OSError as exc:
            print(f"mcp   listening on {host or '0.0.0.0'} only, not {other}: {exc}", file=sys.stderr, flush=True)
    return socks


def _bound(host: str, port: int):
    import socket
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            # Its own socket per stack, so an IPv4 client is never seen as ::ffff:127.0.0.1.
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    return sock


def stale_report(port: int, pid: int, procs=None, probes=None) -> list[str]:
    """With the port bound here, every other server for it is draining an old client's stream. #1155, #1166."""
    from harness import mcp_peers, watchdog, watchdog_observe
    if mcp_peers.port_of(f"-m harness.mcp_server --port {port}") is None:
        return []
    probes = watchdog_observe.Probes() if probes is None else probes
    procs = probes.processes() if procs is None else procs
    if procs is None:
        return ["mcp   stale check skipped: the process table cannot be read here"]
    found = mcp_peers.stale(procs, pid, port)
    listing = probes.mcp_connections(port) if found else None
    held = mcp_peers.clients(listing, port) if listing is not None else {}
    lines = []
    for p in found:
        lines.append(f"mcp   STALE server pid {p.pid} (up {p.elapsed_s:.0f}s) holds no listener on :{port} "
                     "and still serves the tool list it started with")
        lines += [f"mcp     its client {mcp_peers.describe(c, procs)}" for c in held.get(p.pid, [])]
    if found:
        lines.append(f"mcp   stop them with: {mcp_peers.stop_command([p.pid for p in found])}; "
                     f"{watchdog.STALE_MCP_REMEDY}")
    return lines


if __name__ == "__main__":
    main()
