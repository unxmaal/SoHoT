"""Why a verdict happened, as a column and a class rather than prose. #408.

The vocabulary for verdicts.reason, the failure classes a runner reports on
each result row, the one adapter that reads upstream error text, and the
legacy classifier that backfills rows written before the column existed.
"""
from __future__ import annotations

import re

#: verdicts.reason. The only place the vocabulary is defined.
REASONS = {
    "candidate": "the candidate's own result: it ran and passed or failed, its "
                 "snapshot lacks a file, it is not a model, it scored low",
    "harness": "this harness could not deliver the request; nothing is known "
               "about the candidate",
    "runtime": "the installed runtimes cannot build it; a newer version, or a runner, format "
               "reader, package or policy this harness lacks (the until names which), may",
    "machine": "this machine lacks the runtime, ceiling or disk it needs, or "
               "faulted running it; another machine may not",
    "memory": "not enough free memory right now",
    "limit": "a limit this harness chose was hit: token budget, timeout, "
             "download cap",
    "upstream": "the candidate's upstream is gone or idle",
    "reopened": "a named reopen (retraction, retest) of an earlier verdict",
    "owner": "the owner declined it by name (soh decline); no retest reopens it",
    "owner_preference": "the owner, shown blind pairs of its outputs beside the incumbent's, did not prefer it",
}
CANDIDATE, HARNESS, RUNTIME, MACHINE, MEMORY, LIMIT, UPSTREAM, REOPENED, OWNER, OWNER_PREFERENCE = REASONS

# Failure classes, set on each result row by the runner where it failed.
SERVER_DEAD = "server_dead"
#: A candidate whose screens killed the shared mlx server screen_server_kills times on one runtime version. #1544.
KILLS_SERVER = "kills_server"
GPU_FAULT = "gpu_fault"
REFUSED_BY_GATEWAY = "refused_by_gateway"
HARNESS_ERROR = "harness_error"
LOAD_FAILED_RUNTIME = "load_failed_runtime"
#: The runner's venv lacks a package its library imports when installed (ftfy for diffusers): ours, not the model's. #1008.
MISSING_PACKAGE = "missing_package"
LOAD_FAILED_LAYOUT = "load_failed_layout"
#: llama-server said it failed to load and no loader log says why: nothing is known yet. #953.
LOAD_LOG_UNREAD = "load_log_unread"
#: The GGUF's own header disagrees with itself: a fault in the upload, not the runtime. #953.
LOAD_FAILED_FILE = "load_failed_file"
#: Our copy of the GGUF is shorter than its header says: refetch it. #953.
SHORT_COPY = "short_copy"
#: Our snapshot lacks files the runner opens (huggingface_hub IncompleteSnapshotError): the fetch's fault, refetch. #1040.
INCOMPLETE_COPY = "incomplete_copy"
#: A speculative-decoding drafter llama-server will not load without its target's context. #1039.
ATTACHMENT = "attachment"
TIMEOUT = "timeout"
TOKEN_BUDGET_EXHAUSTED = "token_budget_exhausted"
#: Stopped at its lane-model's yield stop point, where tasks still running rarely pass; a fail. #1127.
STOPPED_LOW_YIELD = "stopped_low_yield"
#: An agent run stopped at the step cap we chose. #695.
STEP_CAP = "step_cap"
#: A case whose prompt and reply budget do not fit the context the candidate is served at. #695.
CONTEXT_EXCEEDED = "context_exceeded"
#: Our llama-server plan (harness.context) does not serve the stem under the limits we chose; nothing loaded. #1047.
PLAN_REFUSED = "plan_refused"
#: llama-server's shared KV pool filled and it failed every request in flight; says nothing about the model. #748.
POOL_FULL = "pool_full"
#: A case whose KV would leave less than memory.MIN_HEADROOM_GB safely available: deferred, never sent. #1482.
MEMORY_DEFERRED = "memory_deferred"
MISSING_FILE_IN_SNAPSHOT = "missing_file_in_snapshot"
CRASHED = "crashed"
CONTENT_FAILED = "content_failed"
#: Speech that ran past the runaway rate: the candidate's failure, cut by a ceiling we chose. #637.
RUNAWAY = "runaway"
#: A reply cut at the token budget that was looping or collapsed: no budget limit; a screen declines it per #691. #955.
DEGENERATE = "degenerate"
#: An image or video of one colour, as a NaN decode casts to black: a numeric fault, not the model's content. #1013.
BLANK_OUTPUT = "blank_output"
#: An abort inside Apple's MPS backend (LLVM ERROR on an mps op, MPSGraph assertion). #604.
BACKEND_FAULT = "backend_fault"
#: A repo-lane reply whose diff git cannot apply: the candidate's own failure. #887.
INVALID_PATCH = "invalid_patch"
#: A repo-lane reply with no diff and tool-call markup: the model acted as an agent with no tools. #1129.
TOOL_CALL = "tool_call"
#: The repo lane's mirror, checkout or environment could not be built; the model never ran. #887.
ENVIRONMENT_ERROR = "environment_error"

#: A verdict's class, not a row's: the adopt gate lacked the power to see the effect. #479.
UNDERPOWERED = "underpowered"
#: A verdict's class: the paired run stopped at its deadline, so it decided nothing. #673.
INCONCLUSIVE = "inconclusive"
#: A verdict's class: the lane has too few cases for any repeat to see the effect, so nothing ran. #993.
LANE_TOO_SMALL = "lane_too_small"
#: A verdict's class: the holdout gate passed and the cases it was not decided on have not confirmed it yet. #725.
CONFIRMING = "confirming"
#: A verdict's class: a perceptual lane's holdout win waits for the owner's blind picks. #2183.
AWAITING_OWNER = "awaiting_owner"
#: A verdict's class: the owner's picks did not prefer the challenger. #2183.
OWNER_DECLINED = "owner_declined"
#: A verdict's class: a run's share of the sweep passed a fetchable row over; rank ages on it. #1288, #1779, #2020.
PASSED_OVER = "passed_over"

#: class -> (screen outcome, reason), in precedence order when rows disagree.
CLASSES = {
    SERVER_DEAD: ("queued", HARNESS),
    GPU_FAULT: ("declined", MACHINE),
    REFUSED_BY_GATEWAY: ("queued", HARNESS),
    HARNESS_ERROR: ("queued", HARNESS),
    ENVIRONMENT_ERROR: ("queued", HARNESS),
    LOAD_LOG_UNREAD: ("queued", HARNESS),
    SHORT_COPY: ("queued", HARNESS),
    INCOMPLETE_COPY: ("queued", HARNESS),
    MEMORY_DEFERRED: ("queued", MEMORY),
    POOL_FULL: ("queued", LIMIT),
    TIMEOUT: ("declined", LIMIT),
    TOKEN_BUDGET_EXHAUSTED: ("declined", LIMIT),
    STOPPED_LOW_YIELD: ("declined", LIMIT),
    STEP_CAP: ("declined", LIMIT),
    CONTEXT_EXCEEDED: ("declined", LIMIT),
    PLAN_REFUSED: ("declined", LIMIT),
    ATTACHMENT: ("declined", CANDIDATE),
    MISSING_PACKAGE: ("declined", RUNTIME),
    KILLS_SERVER: ("declined", RUNTIME),
    LOAD_FAILED_RUNTIME: ("declined", RUNTIME),
    LOAD_FAILED_FILE: ("declined", CANDIDATE),
    LOAD_FAILED_LAYOUT: ("declined", RUNTIME),
    BACKEND_FAULT: ("declined", RUNTIME),
    BLANK_OUTPUT: ("declined", RUNTIME),
    MISSING_FILE_IN_SNAPSHOT: ("broken", CANDIDATE),
    CRASHED: ("broken", CANDIDATE),
    DEGENERATE: ("broken", CANDIDATE),
    CONTENT_FAILED: ("broken", CANDIDATE),
    TOOL_CALL: ("broken", CANDIDATE),
    INVALID_PATCH: ("broken", CANDIDATE),
    RUNAWAY: ("broken", CANDIDATE),
}

#: After one of these the shared server or the GPU is suspect, so a loop stops.
STOPS = (SERVER_DEAD, KILLS_SERVER, GPU_FAULT)

#: Classes after which the shared mlx server died; the screen waits for the watchdog to restart it. #1544.
SERVER_DIED = (SERVER_DEAD, KILLS_SERVER)

#: Classes that mean our copy of the weights is wrong: the screen stands it down and fetch takes it again.
REFETCH = (SHORT_COPY, INCOMPLETE_COPY)

#: Classes that mean the request never reached a model.
NEVER_RAN = tuple(c for c, (_, r) in CLASSES.items() if r in (HARNESS, MEMORY))

#: Classes of a reply cut at the token budget, which the lane's grader never saw. #1113.
CUT = (TOKEN_BUDGET_EXHAUSTED, DEGENERATE, STOPPED_LOW_YIELD)


def first(classes) -> str:
    """The class that decides a run whose rows report several."""
    have = set(classes or ())
    return next((c for c in CLASSES if c in have), "")


def limits() -> dict:
    """The limits this harness currently chooses, by `limit:` predicate name; the knob registry is the source. #636."""
    from harness import knobs
    return knobs.limits()


# ---------------------------------------------------------------------------
# The adapter: upstream error text read once, where a runner catches it.
# ---------------------------------------------------------------------------

RUNNER, STDERR = "runner", "stderr"

_SERVER_DEAD = ("generation thread died",)
#: llama-server 0.5.0's error to every in-flight task when a decode finds no room in the pool. #748.
_POOL_FULL = ("context size has been exceeded",)
_INCOMPLETE_COPY = re.compile(r"cached snapshot .{0,400}? is incomplete: \d+ file\(s\) are missing")
_GPU_FAULT = ("kiogpucommandbuffercallbackerrortimeout", "gpu timeout error")
_GATEWAY = ("invalid model name", "gateway returned http 400",
            "is the gateway up", "connection refused",
            # gateway_switch.DRAINING: a switch refused the request, the model never saw it. #703.
            "the gateway is draining",
            # batch.BUSY: another batch holds the serving machine, the model never saw it. #769.
            "the serving machine is busy with another batch")
#: What a server says when a request does not fit the context it is served at: llama-server, vLLM, LiteLLM. #695, #692.
OVER_CONTEXT = re.compile(r"exceeds? the available context|context.?window.?exceeded|maximum context length"
                          r"|context length exceeded|exceeds? (the )?context (size|window|length)|max_model_len", re.I)
#: llama-server's 500 for a reply that stopped inside a tool call's arguments: truncated JSON, not malformed. #1547.
CUT_TOOL_CALL = re.compile(r"failed to parse tool call arguments.{0,200}?unexpected end of input", re.I | re.S)
#: A tts stream the audio server dropped and logged no traceback for (harness.audio.StreamDropped). #1036.
NO_SERVER_TRACEBACK = "no traceback in the audio server's log"
_HARNESS = ("no cases of a modality it can run", "no candidate matched any case",
            "no module named", "error while finding module specification",
            "command not found", "guidance_scale has to be",
            # A package our hf-task venv lacks, not the model. #562.
            "installed to convert a slow tokenizer",
            # transformers offline with weights the fetch never finished. #563.
            "run the library in offline mode",
            # huggingface_hub offline with no snapshot its refs resolve to, through the gateway. #799.
            "cannot find an appropriate cached snapshot folder",
            # transformers' requires_backends tail: a backend the venv lacks (torchvision). #601.
            "restart your runtime after installation", "venv lacks a package", NO_SERVER_TRACEBACK,
            # urllib3's pool failing to reach a host from the serving process: the network, not the model. #1036.
            "httpsconnectionpool(", "httpconnectionpool(",
            # serving.route or ds4 refused the spec before anything loaded. #1047.
            "is not served")
#: serving._servable's refusal of a stem the recorded llama-server plan does not serve. #1047.
_PLAN_REFUSAL = re.compile(r"llamacpp:(\S+) is not served: (refused: [^|\n]*)", re.I)
#: Plan refusals that are our GGUF header reader's gap rather than a limit. #1047.
_PLAN_READER_GAPS = ("gives no trained context or kv shape", "unreadable gguf header")
#: In stderr this is our missing script; in a loader's error it is the snapshot's.
_ABOUT_THE_SNAPSHOT = ("no such file or directory",
                       "does not appear to have a file named")
#: A loader naming a file absent from our own hub snapshot: we sent it to the wrong runtime or under-fetched. #911.
_OUR_SNAPSHOT = re.compile(r"no such file or directory: '[^']*/snapshots/[^/']+/[^']+'")
_LOAD_FAILED = "gateway returned http 404"
_ARCHITECTURE_GAPS = ("model type", "modelargs", "parameters not in model",
                      "required positional argument")
_LLAMACPP_LOAD_FAILED = ("failed to load",)
#: llama-server's own 500 body names the router alias that failed. #953.
_LLAMACPP_ALIAS = re.compile(r"model name=(\S+?) failed to load")
#: A router child's error line: `[<port>] <time> E <message>`. #953.
_CHILD_ERROR = re.compile(r"^\[\d+\] \S+ E (.+)$", re.M | re.I)
#: The loader read past the end of our copy. #953.
_GGUF_SHORT = ("not within the file bounds", "unexpectedly reached end of file",
               "failed to read magic")
#: The file's header is inconsistent with itself, before any tensor data is read. #953.
_GGUF_HEADER_FAULT = re.compile(r"tensor '[^']*' has offset \d+, expected \d+|invalid magic characters"
                                r"|failed to read key-value pairs|failed to read tensor info"
                                r"|duplicate key|duplicate tensor name|not a multiple of block size")
#: llama.cpp's refusal to load a drafter without the target model's context (ctx_other). #1039.
_NEEDS_TARGET = ("requires ctx_other",)
#: What a newer llama.cpp can add. #953.
_LLAMACPP_GAPS = ("unknown model architecture", "unknown pre-tokenizer type", "invalid ggml type")
_DIFFUSERS_LAYOUT_GAPS = ("can't find a pipeline linked to", "were passed")
#: mlx-lm's and mflux's words for a weights directory the repo's layout lacks. #951, #1545.
NO_SAFETENSORS = ("no safetensors found", "no safetensors files found")
#: A lane's runner that cannot open the repo's layout: a runner gap, never a fault of the repo. #951.
_RUNNER_LAYOUT_GAPS = ("does not appear to have a file named model_index.json",
                       *NO_SAFETENSORS, "could not determine model type",
                       # scripts/acestep_generate.py's own exit for a checkpoint ACE-Step cannot build.
                       "dit init failed")
_NO_PIPELINE_CLASS = re.compile(r"has no attribute \w+pipeline\b")
_ACESTEP_INIT_EXIT = re.compile(r"\bexit 3\b")
#: mlx-audio's stt server on a repo with no HuggingFace processor (the mlx whisper repos, RULE #188). #1021.
_STT_NO_PROCESSOR = "processor not found"
_ENGINE_HEADS = ("mflux", "diffusers", "diffusers-video", "acestep", "hf-ocr",
                 "rerank", "embed", "hf-pii")
#: A repo whose modelling code is its own: hf-task never executes it. #562.
_REMOTE_CODE = ("trust_remote_code",)
#: The audio server (mlx-audio) answers 500 when it cannot build the model.
_AUDIO_HEADS = ("tts", "stt")
_AUDIO_LOAD_FAILED = ("failed to load model",)
_RUNAWAY = ("tts ran away",)
#: Module (or the name it binds) -> the distribution that installs it: the optional imports our runners' libraries guard. #1008.
#: Each is pinned in the venv whose runner imports it; one no runner here can raise is not listed. #1027.
RUNNER_PACKAGES = {"ftfy": "ftfy", "bs4": "beautifulsoup4", "beautifulsoup": "beautifulsoup4",
                   "sentencepiece": "sentencepiece", "torchvision": "torchvision",
                   "google.protobuf": "protobuf", "torchsde": "torchsde", "tiktoken": "tiktoken",
                   "timm": "timm", "accelerate": "accelerate", "scipy": "scipy", "soundfile": "soundfile"}
_MISSING_NAME = re.compile(r"nameerror: name '([\w.]+)' is not defined|no module named '([\w.]+)'")
#: diffusers' and transformers' requires_backends texts, which name the library in words ("Beautiful Soup", "Torchvision"). #1031.
_MISSING_LIBRARY = re.compile(r"requires the ([\w. -]+?) library but it was not found|make sure to install `?([\w.-]*\w)")


def _any(low: str, phrases) -> str:
    return next((p for p in phrases if p in low), "")


def mps_abort(text: str) -> bool:
    """An abort inside the MPS backend: LLVM ERROR on an mps op, or an MPSGraph assertion. #604."""
    low = (text or "").lower()
    if "failed assertion" in low:
        return "mpsgraph" in low
    if "llvm error" in low:
        return '"mps.' in low or "mps_" in low
    return False


#: huggingface_hub offline asking the registry for a repo no cached snapshot answers. #1546.
_OFFLINE_REPO = re.compile(r"Cannot reach https?://[^/\s]+/api/models/([\w.-]+/[\w.-]+)/")


def offline_repo(text: str) -> str:
    """The repo an offline load looked for and the hub cache did not hold, or "". #1546."""
    m = _OFFLINE_REPO.search(text or "")
    return m.group(1) if m else ""


def backend_abort(lines) -> str:
    """The one line naming an MPS abort in a stderr tail, or ""; the LLVM line takes the op after it."""
    lines = list(lines)
    for i, line in enumerate(lines):
        if "llvm error" in line.lower():
            joined = " ".join(s.strip() for s in lines[i:i + 2])
            if mps_abort(joined):
                return joined
        elif mps_abort(line):
            return line.strip()
    return ""


def in_our_snapshot(text: str) -> bool:
    """A failure naming a file missing from a snapshot on this machine. #911."""
    return bool(_OUR_SNAPSHOT.search((text or "").lower()))


_MISSED_FILE = re.compile(r"no such file or directory: '[^']*/models--([^/'-]+)--([^/']+)/snapshots/[^/']+/([^']+)'", re.I)


def snapshot_miss(text: str) -> tuple[str, str] | None:
    """(repo, file) of the first file a failure says our hub snapshot lacks, else None. #2275."""
    got = _MISSED_FILE.search(text) if text else None
    return (f"{got.group(1)}/{got.group(2)}", got.group(3)) if got else None


def llamacpp_alias(text: str) -> str:
    """The router alias llama-server's 500 says failed to load, or "". #953."""
    got = _LLAMACPP_ALIAS.search(text or "")
    return got.group(1) if got else ""


def child_errors(lines) -> list[str]:
    """A router child's error messages, prefix and level cut, whitespace folded. #953."""
    return [" ".join(m.group(1).split()) for line in lines
            for m in [_CHILD_ERROR.match(line.rstrip())] if m]


def _llamacpp_load(low: str) -> str:
    """A llama-server load failure's class, read from the child's own log when the text carries it. #953."""
    if _any(low, _GGUF_SHORT):
        return SHORT_COPY
    if _GGUF_HEADER_FAULT.search(low):
        return LOAD_FAILED_FILE
    if needs_target(low):
        return ATTACHMENT
    if _any(low, _LLAMACPP_GAPS) or _CHILD_ERROR.search(low):
        return LOAD_FAILED_RUNTIME
    return LOAD_LOG_UNREAD


def plan_refusal(text: str) -> tuple[str, str]:
    """(stem, why) when the text carries our llama-server plan's refusal of a stem, else ("", ""). #1047."""
    got = _PLAN_REFUSAL.search(text or "")
    return (got.group(1), got.group(2).strip()) if got else ("", "")


def _plan_class(low: str) -> str:
    if "truncated gguf header" in low:
        return SHORT_COPY
    return LOAD_FAILED_LAYOUT if _any(low, _PLAN_READER_GAPS) else PLAN_REFUSED


def needs_target(text: str) -> bool:
    """llama.cpp refused a drafter that loads only beside its target model. #1039."""
    return bool(_any((text or "").lower(), _NEEDS_TARGET))


def _runner_dist(name: str) -> str:
    """The RUNNER_PACKAGES distribution a module, bound name or distribution name stands for, or ""."""
    got = RUNNER_PACKAGES.get(name) or RUNNER_PACKAGES.get(name.partition(".")[0])
    canon = re.sub(r"[-_.]+", "-", name)
    return got or next((d for d in RUNNER_PACKAGES.values() if re.sub(r"[-_.]+", "-", d) == canon), "")


def missing_package(text: str) -> str:
    """The runner package a NameError, ModuleNotFoundError or requires_backends text says the venv lacks, or "". #1008, #1031."""
    low = (text or "").lower()
    names = [m.group(1) or m.group(2) for m in _MISSING_NAME.finditer(low)]
    names += [(m.group(1) or m.group(2)).replace(" ", "") for m in _MISSING_LIBRARY.finditer(low)]
    return next((d for d in map(_runner_dist, names) if d), "")


def runner_layout_gap(text: str, head: str = "") -> bool:
    """A runner that cannot open the repo's layout, unless the file it missed is in our own snapshot. #951, #911."""
    low = (text or "").lower()
    if _OUR_SNAPSHOT.search(low):
        return False
    return bool(_any(low, _RUNNER_LAYOUT_GAPS) or _NO_PIPELINE_CLASS.search(low)
                or (head == "acestep" and _ACESTEP_INIT_EXIT.search(low))
                or (head == "stt" and _STT_NO_PROCESSOR in low))


def classify(text: str, where: str = RUNNER, candidate: str = "") -> str:
    """The failure class an upstream error text names, or "" from stderr."""
    from harness.serving import LLAMACPP_PREFIX
    low = (text or "").lower()
    head = candidate.partition(",")[0].partition(":")[0].strip()
    if _PLAN_REFUSAL.search(low):
        return _plan_class(plan_refusal(low)[1])
    if _any(low, _SERVER_DEAD):
        return SERVER_DEAD
    if _any(low, _GPU_FAULT):
        return GPU_FAULT
    if mps_abort(low):
        return BACKEND_FAULT
    if _any(low, _POOL_FULL):
        return POOL_FULL
    if _INCOMPLETE_COPY.search(low):
        return INCOMPLETE_COPY
    if missing_package(low):
        return MISSING_PACKAGE
    if runner_layout_gap(low, head):
        return LOAD_FAILED_LAYOUT
    if _LLAMACPP_ALIAS.search(low) or candidate.startswith(LLAMACPP_PREFIX) and all(
            p in low for p in _LLAMACPP_LOAD_FAILED):
        # llama-server's own 500 body, whatever spec reached it: a GGUF repo id routes there too (#583). #1021.
        return _llamacpp_load(low)
    if (_LOAD_FAILED in low or head in _ENGINE_HEADS) and _any(
            low, _ARCHITECTURE_GAPS):
        return LOAD_FAILED_RUNTIME
    if head in _AUDIO_HEADS and _any(low, _AUDIO_LOAD_FAILED):
        return LOAD_FAILED_RUNTIME
    if OVER_CONTEXT.search(low):
        return CONTEXT_EXCEEDED
    if _any(low, _GATEWAY):
        return REFUSED_BY_GATEWAY
    if _any(low, _HARNESS) or _OUR_SNAPSHOT.search(low):
        return HARNESS_ERROR
    if where == STDERR:
        return HARNESS_ERROR if _any(low, _ABOUT_THE_SNAPSHOT) else ""
    if _any(low, _RUNAWAY):
        return RUNAWAY
    if _any(low, _DIFFUSERS_LAYOUT_GAPS) or _any(low, _REMOTE_CODE):
        return LOAD_FAILED_LAYOUT
    if _any(low, _ABOUT_THE_SNAPSHOT):
        return MISSING_FILE_IN_SNAPSHOT
    return CRASHED


# ---------------------------------------------------------------------------
# Backfill only: rows written before failure_class and verdicts.reason.
# ---------------------------------------------------------------------------

def legacy_class(detail: str, candidate: str = "") -> str:
    """A pre-#408 receipt row's class, read from its detail."""
    if not detail:
        return ""
    return classify(detail, RUNNER, candidate)


def legacy_refused(detail: str) -> str:
    """The phrase saying a pre-#408 verdict never reached the candidate."""
    low = (detail or "").lower()
    return (_any(low, ("no measured size",)) or _any(low, _SERVER_DEAD)
            or _any(low, _GATEWAY) or _any(low, _HARNESS)
            or _any(low, ("no such file or directory",)))


def legacy_architecture_gap(detail: str) -> bool:
    low = (detail or "").lower()
    return _LOAD_FAILED in low and bool(_any(low, _ARCHITECTURE_GAPS))


def legacy_layout_gap(detail: str) -> bool:
    return bool(_any((detail or "").lower(), _DIFFUSERS_LAYOUT_GAPS))


def legacy_reason(outcome: str, tier: str, detail: str,
                  reopen_kind: str = "") -> str:
    """verdicts.reason for a row written before the column. "" if unknown."""
    d = (detail or "").strip()
    low = d.lower()
    if reopen_kind or low.startswith("retracted:"):
        return REOPENED
    if outcome in ("screened", "measured"):
        return CANDIDATE
    if tier in ("inspect", "fetch"):
        if low.startswith("too-big") or low.startswith("needs-") \
                or "would leave under the" in low:
            return MACHINE
        if low.startswith("dead") or low.startswith("404") \
                or "not found" in low or "gone" in low:
            return UPSTREAM
        if "no measured size" in low or "no runner in the" in low:
            return HARNESS
        if "past its" in low and "budget" in low or " gib cap" in low:
            return LIMIT
        if low.startswith(("fits", "no-entry-point", "unknown", "bytes=",
                           "downloaded")) or "attaches to a model" in low \
                or outcome == "ignored":
            return CANDIDATE
        return ""
    if tier in ("judge", "adopt"):
        if low.startswith("not measured:"):
            return HARNESS
        return CANDIDATE
    if low.startswith("not screened:") and "safely available" in low:
        return MEMORY
    if "spent the whole" in low and "budget" in low:
        return LIMIT
    if "timed out after" in low:
        return LIMIT
    if low.startswith("the installed runtime could not load it") \
            or low.startswith("needs its own runner") \
            or low.startswith("the mps backend aborted"):
        return RUNTIME
    if _any(low, _GPU_FAULT) or "[metal]" in low:
        return MACHINE
    if low.startswith("it ran and passed nothing"):
        head = low.split("||", 1)[0]
        return HARNESS if (_any(head, _SERVER_DEAD) or _any(head, _GATEWAY)
                           or _any(head, _HARNESS)) else CANDIDATE
    if low.startswith("not screened:") or low.startswith("not measured:") \
            or legacy_refused(low):
        return HARNESS
    if outcome in ("broken", "declined"):
        return CANDIDATE
    return ""
