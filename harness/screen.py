"""Did it run at all? The rung between a ranked queue and a measurement.

Issue #148's ladder is sweep, inspect, rank, SCREEN, measure. The screen was
specified in #53 and never connected: `evals.run --screen` exists and stamps a
receipt tier, `screened` has been in the store's verdict vocabulary since the
store was built, and nothing has ever written one. So the queue this project
now ranks is ranked for a tier that cannot see it -- the third time in this
ladder that two correct halves had no rung between them.

WHAT A SCREEN ASKS is binary and cheap: did it run, did it emit an artifact.
That is the right question because it is how things have actually failed here
-- seedvr2 crashed 0/3, local-small never closed a tag 0/9, q3-14b returned
null content behind a passing rate. Almost nothing has failed by running and
scoring slightly worse.

THE SCREEN FETCHES WHAT IT RUNS, right before it runs it, and nothing else
does: a queue of weights downloaded ahead of the test that uses them filled
the models volume (#2015). A candidate whose weights are absent is planned as
waiting, and the screen run fetches it when its turn comes.
"""
from __future__ import annotations

import contextlib
import re
import sys
from threading import local as _Local
from pathlib import Path
from typing import NamedTuple

from harness import lanes, reasons

#: lane -> how to spell a candidate of that lane for evals.run, given a model
#: id. Empty means this harness has no way to invoke an arbitrary model in that
#: lane, which is a fact about the harness rather than about the candidate.
#:
#: The specs are the ones evals.run already parses; nothing new is invented
#: here, because a second spelling of the candidate language is the defect that
#: this project has filed twice under other names.
#: mlx_lm.server treats the request's `model` as a live repo id and swaps to
#: it, so a text candidate needs no prefix and no config entry. That is true of
#: every lane in lanes.TEXT_SERVED and only `code` was listed, so `web` and
#: `svg` -- the 3rd and 4th priorities -- reported `no-runner` for a candidate
#: the harness could in fact have screened. Issue #207.
#:
#: A LANE HOLDS MORE THAN ONE ENGINE, in preference order. It held exactly one
#: until 2026-09-21, and that single entry was doing the job of an adoption:
#: `mflux` was the image lane because it had been typed here, and since
#: mflux.ENTRY_POINTS is an enumerated table of families that no discovered
#: repo id is ever in, every challenger the loop found was refused before it
#: could be measured. The incumbent had never won anything. RULE #271's third
#: occurrence and the only one whose fix is not another per-lane patch.
#:
#: The order is INCUMBENT FIRST, which is a claim that measurement can settle
#: and currently has not: when both engines can run a model, the first one
#: listed gets it.
LANE_CANDIDATES = {
    "image": ("mflux:{model}", "diffusers:{model}"),
    # NOT `h3:{model}`. h3 reads one fixed checkpoint directory and takes no
    # repo id, so that spelling would have run MiniMax-H3 against every
    # discovered candidate and recorded the result under the candidate's name.
    # h3 is the lane's incumbent, spelled `h3` with nothing after it.
    "video": ("diffusers-video:{model}",),
    "music": ("acestep:{model}",),
    # A full model is a text candidate; a peft adapter goes to the engine its
    # card names (engines.adapter_engine): nimble or decider. #423, #467.
    "decide": ("{model}", "nimble:{model}", "decider:{model}"),
    # The OS reader is the incumbent, spelled `osocr:auto`; a discovered model is transformers. #562.
    "ocr": ("hf-ocr:{model}",),
    # bm25 is the incumbent; a cross-encoder first, an embedder when its card says so. #563.
    "retrieval": ("rerank:{model}", "embed:{model}"),
    # pii-regex is the incumbent; a discovered model is a transformers token tagger. #564.
    "pii": ("hf-pii:{model}",),
    # A GGUF instruct model on llama-server, which enforces the reply schema. #654.
    "claims": ("{model}",),
    # A text candidate as an MCP client of the run book's pinned app. #1209.
    "craft": ("{model}",),
    # Named engines only, never screened; a model here is a TransNetV2 device. #1208.
    "shots": ("transnetv2:{model}",),
    "stt": ("stt:{model}",),
    "tts": ("tts:{model}",),
    **{lane: ("{model}",) for lane in lanes.TEXT_SERVED},
}

#: Why a row cannot be screened. Reported per row rather than filtered away: a
#: queue that silently drops what it cannot run looks like a queue that ran out.
WAITING, NO_RUNNER, READY = "waiting-on-fetch", "no-runner", "ready"


#: Weights that load onto a base: an attachment when the listing agrees. #949.
WEIGHT_KINDS = ("lora", "adapter", "controlnet", "textual_inversion")
#: A non-model (PoopMan333/Video_Tools, #249): an attachment only when the listing holds no weights.
TOOL_WORDS = ("browser", "extension", "plugin", "toolkit", "cli-tool", "workflow")
#: gui, image-editing, video-editing, embedding and comfyui are capabilities full models carry too. #563, #949.
NOT_A_MODEL = WEIGHT_KINDS + TOOL_WORDS

#: Whole tags that are a model in their own right despite naming a weight kind.
NOT_A_MODEL_EXCEPTIONS = ("lora-ready",)

#: Tag namespaces that name another repo or a class, never this one's kind. #949.
FOREIGN_NAMESPACES = ("dataset", "base_model", "diffusers", "license", "arxiv", "doi", "region")

#: A weight file under this, with nothing saying "full model", is adapter-sized. #949.
ADAPTER_FLOOR_BYTES = 4 * 2**30

#: A speculative-decoding drafter: it loads only beside its target model. #1039.
DRAFTER = "drafter"
#: Whole tags only a drafter carries; `dflash` alone does not (XiaomiMiMo's full model has it). #1039.
DRAFTER_TAGS = ("draft-model", "speculative-decoding-draft")
#: GGUF general.architecture values llama.cpp loads only with a target's context. #1039.
DRAFTER_ARCHITECTURES = ("dflash",)

#: listing_kind's answers; None is a listing nobody read.
ADAPTER, MODEL, LOOSE, BULK, EMPTY = "adapter", "model", "loose", "bulk", "empty"


def _tags(words) -> list[str]:
    if isinstance(words, str):
        words = words.split()
    out = []
    for t in words or ():
        t = str(t).strip().strip(",;()[]").lower()
        space, sep, rest = t.partition(":")
        if not t or (sep and space in FOREIGN_NAMESPACES) or t in NOT_A_MODEL_EXCEPTIONS:
            continue
        out.append(rest if sep and rest else t)
    return out


def _weight_word(tags) -> tuple[str, bool]:
    """The weight kind the tags name and whether a whole tag names it, else ("", False)."""
    for word in WEIGHT_KINDS:
        if word in tags:
            return word, True
    for word in WEIGHT_KINDS:
        if any(word in re.split(r"[\s\-./]+", t) for t in tags):
            return word, False
    return "", False


def listing_kind(files, config=None, found=None) -> str | None:
    """What a listing says it is, read through harness.variants: ADAPTER, MODEL, LOOSE, BULK, EMPTY, or None. #949."""
    if files is None:
        return None
    from harness import variants
    names = [str(s.get("rfilename", "") if isinstance(s, dict) else s).lower() for s in files]
    root = {n for n in names if "/" not in n}

    def adapter_file(n):
        base = n.rpartition("/")[2]
        return base == "adapter_config.json" or base.startswith("adapter_model.")
    if any(adapter_file(n) for n in root):
        return ADAPTER
    config = config or {}
    if "model_index.json" in root or config.get("model_type") or config.get("architectures"):
        return MODEL
    if found is None:
        found = variants.variants(files)
    if any(v.format in (variants.DIFFUSERS, variants.MISTRAL)
           or (v.format in (variants.GGUF, variants.COMFYUI)
               and not any(re.search(r"lora|adapter", f.lower()) for f in v.files))
           for v in found):
        return MODEL
    if any(adapter_file(n) for n in names):
        return ADAPTER
    weights = variants._weights(files)
    if not weights:
        return EMPTY
    largest = max(size for _, size in weights)
    if "config.json" in root:
        return LOOSE
    if largest < ADAPTER_FLOOR_BYTES:
        from harness import cuts
        cuts.cut("adapter_floor", f"a listing whose largest weight is {largest} bytes read as loose weights")
        return LOOSE
    return BULK


def is_drafter(words, config=None, gguf=None) -> bool:
    """A drafter by whole tag, config architecture (DFlashDraftModel) or GGUF architecture. #1039."""
    if any(t in DRAFTER_TAGS for t in _tags(words)):
        return True
    if any(str(a).lower().endswith("draftmodel") for a in (config or {}).get("architectures") or ()):
        return True
    return str((gguf or {}).get("architecture") or "").strip().lower().rstrip("0123456789") in DRAFTER_ARCHITECTURES


def is_attachment(words, files=None, config=None, found=None, gguf=None) -> str:
    """The kind that says this attaches to a model, or "": whole tags only, and a read listing decides. #949."""
    if is_drafter(words, config, gguf):
        return DRAFTER
    tags = _tags(words)
    weight, whole = _weight_word(tags)
    kind = listing_kind(files, config, found)
    if kind == MODEL:
        return ""
    if weight and (whole or (kind is None and isinstance(words, str))):
        return weight
    if (weight and kind == LOOSE) or kind == ADAPTER:
        return ADAPTER
    if kind in (None, EMPTY):
        return next((w for w in TOOL_WORDS if w in tags), "")
    return ""


def tags_support(word: str, tags) -> bool:
    """Whether the current rule could store `word` from these tags; False marks an older rule's answer. #949."""
    word = (word or "").strip().lower()
    if word in (ADAPTER, DRAFTER):
        return True
    return word in NOT_A_MODEL and word in _tags(tags)


#: Attachment kinds that are weights an adapter-loading engine can apply. A
#: ComfyUI pack or a browser tool is not, whatever lane it carries. #423.
ADAPTER_KINDS = ("lora", "adapter")


def takes_attachment(lane: str, kind: str) -> bool:
    """Whether some engine of `lane` loads an attachment of this kind onto
    its base, so it can be screened rather than dropped. #423."""
    if (kind or "").strip().lower() not in ADAPTER_KINDS:
        return False
    from harness import engines
    return any(engines.loads_adapters(s)
               for s in LANE_CANDIDATES.get(lanes.canonical(lane), ()))


#: A GGUF file served by llama-server's router, named by its stem. #295.
from harness.serving import LLAMACPP_PREFIX, VLLM_PREFIX  # noqa: E402


def candidate_for(lane: str, model: str, attaches_to: str = "",
                  conn=None, card=None) -> str:
    """The best spelling of `model` for this lane, or "" when it has none.

    THE FIRST ENGINE THAT CAN ACTUALLY RUN IT WINS, not simply the first one
    listed. A lane with two engines whose first entry refuses most of what
    discovery finds would otherwise be a lane with one engine and a longer
    table.

    When NO engine takes it, the first spelling comes back anyway rather than
    "": the caller needs a spec to report the gap against, and `no_runner`
    holds the reason. "" is reserved for the two cases where there is nothing
    to spell at all -- no lane, or an attachment.

    ALREADY-SPELLED SPECS PASS THROUGH. A challenger arrives from the store as
    a bare repo id and is wrapped once; the INCUMBENT arrives from
    winners.typed() already spelled `mflux:flux2-klein-4b`, and wrapping it
    again produced `mflux:mflux:flux2-klein-4b`, which resolve() rejects. So
    the lane's own control contributed no cases, the challenger ran alone, and
    the run printed the pairing it intended above a receipt with one candidate
    in it. A candidate measured beside a control that did not run says nothing
    about the candidate. Issue #214.

    `attaches_to` is the stored word (proposals.attaches_to), never prose. #414.
    An adapter goes to the one engine its card (`card`, else the store's row
    via `conn`) identifies, and to none when nothing identifies it. #467.
    """
    specs = LANE_CANDIDATES.get(lanes.canonical(lane), ())
    from harness import ds4
    if model.startswith((ds4.PREFIX, VLLM_PREFIX)):
        return model
    if not attaches_to and lanes.canonical(lane) in lanes.TEXT_SERVED:
        if card is None and conn is not None:
            from harness import memory_store as ms
            card = ms.card_of(conn, model)
        if (card or {}).get("runtime_needed") == "vllm":
            # Weights only vLLM loads go to its server, never to mlx_lm.server. #960.
            return f"{VLLM_PREFIX}{model}"
    if not attaches_to and lanes.canonical(lane) in lanes.GGUF_SERVED and ds4.recognised(model, card):
        # ds4's own GGUFs load in ds4-server and nowhere else. #611.
        return ds4.spec_for(model, (card or {}).get("siblings"), conn=conn)
    if attaches_to:
        if not takes_attachment(lane, attaches_to):
            return ""
        from harness import engines
        if card is None and conn is not None:
            from harness import memory_store as ms
            card = ms.card_of(conn, model)
        owner = engines.adapter_engine(model, card)
        specs = tuple(s for s in specs if engines.loads_adapters(s)
                      and s.partition(":")[0] == owner)
    if not specs:
        return ""
    if not attaches_to and len(specs) > 1:
        from harness import engines
        if card is None and conn is not None:
            from harness import memory_store as ms
            card = ms.card_of(conn, model)
        specs = engines.by_card(specs, card)
    if lanes.canonical(lane) == "svg":
        # OmniSVG runs only through its own runner, not a text server. #318.
        from evals.runners.omnisvg import MODELS
        for size, (_, repo) in MODELS.items():
            if model == repo:
                return f"omnisvg:{size}"
    if lanes.canonical(lane) in (*lanes.TEXT_SERVED, "claims"):
        from harness import gguf
        stem = gguf.fetched(model, conn)
        if stem:
            return f"{LLAMACPP_PREFIX}{stem}"
    if lanes.canonical(lane) == "stt":
        from harness import runner_gaps
        if runner_gaps.whisper_in_process(model, card):
            # mlx-audio's server cannot load the mlx whisper repos; mlx-whisper runs them here (RULE #188). #1021.
            return f"stt:{model},backend=whisper"
    for spec in specs:
        prefix = spec.split("{model}", 1)[0]
        if prefix and model.startswith(prefix):
            return model
    from harness import engines
    if model.partition(",")[0].partition(":")[0] in engines.names():
        # Already a spec for some engine: video's default is bare `h3`, and
        # wrapping it made `diffusers-video:h3`. #343.
        return model
    built = [spec.format(model=model) for spec in specs]
    for spec in built:
        if not no_runner(spec):
            return spec
    return built[0]


def no_runner(spec: str) -> str:
    """Why nothing here can run `spec`, or "".

    A LANE HAVING A RUNNER IS NOT THE SAME QUESTION AS A RUNNER TAKING THIS
    MODEL. `candidate_for` only proved the lane has a spec template, so every
    discovered image candidate came back `ready`, was downloaded, and was then
    refused by evals.run for "no cases of a modality it can run" -- because
    engines.resolve raises on a model no mflux entry point serves,
    modality_of falls through to None, and a text candidate matches no image
    case. The refusal is correctly non-terminal (the harness failed, not the
    candidate), so the same candidate was re-fetched and re-screened on every
    sweep, forever, and the image lane could never screen anything the loop
    found. Asked here, before the disk is spent.
    """
    if not spec:
        return ""
    from harness import engines
    head, sep, _ = spec.partition(":")
    if not sep or head not in engines.names():
        # ONLY A PROCESS ENGINE CAN BE ASKED THIS. A text lane's candidate is
        # the bare repo id, which mlx_lm.server swaps to live, and `tts:`/
        # `stt:` are runner prefixes rather than engines. Asking resolve()
        # about those calls every ordinary code candidate unrunnable, which
        # is what the negative control in the end-to-end suite caught.
        return ""
    try:
        engines.resolve(spec)
    except ValueError as exc:
        return str(exc).split(". ", 1)[0]
    return ""


#: The eval cases the screen draws from.
CASES = Path(__file__).resolve().parent.parent / "evals" / "cases"


_held = _Local()


@contextlib.contextmanager
def cases_held():
    """The case set is read once, and each lane's cases filtered once, inside this block: one prefilter pass asks per candidate. #2280."""
    if getattr(_held, "seen", None) is not None:
        yield
        return
    _held.seen = {}
    try:
        yield
    finally:
        _held.seen = None


def _cases(root: str) -> tuple:
    seen = getattr(_held, "seen", None)
    if seen is not None and root in seen:
        return seen[root]
    from harness import holdout
    got = holdout.shared_cases(root)
    if seen is not None:
        seen[root] = got
    return got


def _lane_cases(root: str, lane: str) -> list:
    seen = getattr(_held, "seen", None)
    key = (root, lane)
    if seen is not None and key in seen:
        return seen[key]
    got = [c for c in _cases(root) if c.modality == lane]
    if seen is not None:
        seen[key] = got
    return got


def case_gap(lane: str, spec: str) -> str:
    """Why no case in `lane` fits this candidate's method, or "". #555, RULE #219."""
    from evals.run import method_of
    lane = lanes.canonical(lane)
    mine = _lane_cases(str(CASES), lane)
    method = method_of(spec)
    if not mine or any(not c.methods or method in c.methods for c in mine):
        return ""
    wants = ", ".join(f"{c.id} takes {'/'.join(c.methods)}" for c in mine)
    return f"no {lane} case fits the {method} method ({wants})"


#: Libraries a full model ships in that no engine here loads, whatever its lane. #798, #949.
FOREIGN_LIBRARIES = {"comfyui": "weights packaged for ComfyUI, which no engine here loads"}


def by_hand(lane: str, model: str, conn=None, card=None) -> str:
    """What runs a candidate of a lane discovery never screens (lanes.BY_HAND). #1282."""
    lane = lanes.canonical(lane)
    if lane != "vision":
        return f"the {lane} lane runs by hand"
    if card is None and conn is not None:
        from harness import memory_store as ms
        card = ms.card_of(conn, model)
    from evals import vision
    return f"the vision lane runs by hand: soh vision run --candidate {vision.candidate_for(model, card)}"


def runner_gap(lane: str, model: str, attaches_to: str = "",
               conn=None, card=None) -> str:
    """Why no runner here takes this candidate, or "". `no_runner` asks of a
    spec; this also answers for an adapter no engine is known to load. #467."""
    if lanes.canonical(lane) in lanes.BY_HAND:
        return by_hand(lane, model, conn=conn, card=card)
    spec = candidate_for(lane, model, attaches_to, conn=conn, card=card)
    from harness import ds4
    if spec.startswith(ds4.PREFIX):
        if lanes.canonical(lane) in ds4.NOT_SERVED:
            return ds4.NOT_SERVED[lanes.canonical(lane)]
        try:
            ds4.parse(spec)
        except ValueError as exc:
            return str(exc)
        return case_gap(lane, spec)
    if spec.startswith(VLLM_PREFIX):
        from harness import vllm
        return case_gap(lane, spec) if vllm.available() else f"needs-vllm: {vllm.absent()}"
    if spec:
        from harness import engines
        if card is None and conn is not None:
            from harness import memory_store as ms
            card = ms.card_of(conn, model)
        if (card or {}).get("runtime_needed") == "vllm":
            return f"needs vllm, which serves only the {', '.join(lanes.TEXT_SERVED)} lanes here"
        library = str((card or {}).get("library") or (card or {}).get("library_name") or "").strip().lower()
        if library in FOREIGN_LIBRARIES:
            return f"needs its own runner: its card names the {library} library, {FOREIGN_LIBRARIES[library]}"
        return no_runner(spec) or case_gap(lane, spec) or engines.card_gap(spec, card)
    if attaches_to and takes_attachment(lane, attaches_to):
        from harness import engines
        return (f"no {lanes.canonical(lane)} engine is known to load this "
                f"{attaches_to}: its name, base model, library and tags name "
                f"none of {', '.join(sorted(engines.ADAPTER_ENGINES))}")
    return ""


def plan(rows, *, missing=None) -> list[dict]:
    """What a screen would do to each row, and what stands in the way.

    `missing` says what a candidate still needs that is not on disk -- ITSELF
    AND WHAT ITS CONFIG NAMES, because a complete repo is not a loadable model.
    Marvis-AI's 8-bit MLX repo is whole and names a tokenizer in a different
    repo; `ready` on that cost a real run to discover, and the screen tier
    exists to be cheap. Injected so this is testable without a cache and
    without a download. Issue #196.
    """
    if missing is None:
        from harness.fetching import missing as _missing
        missing = _missing
    out = []
    for row in rows:
        name = row["name"]
        lane = (row.get("lane") or "").strip().lower()
        attached = row.get("attaches_to") or ""
        spec = candidate_for(lane, name, attached, card=row)
        # A method downloads its base's weights, or none when its runner finds its own. #576.
        from harness import methods
        target = methods.weights_of(name) if methods.is_method(name) else name
        gap = runner_gap(lane, name, attached, card=row)
        absent = [] if not spec or gap or not target else missing(target)
        if not spec or gap:
            state, why = NO_RUNNER, (
                gap if gap
                else f"a {attached}: it attaches to a model rather than being one, "
                f"so no runner takes it as a candidate" if attached
                else f"no runner for the {lane} lane" if lane
                else "no lane, so no case and no metric")
        elif absent == [target] and target != name:
            state, why = WAITING, (f"its base's weights, {target}, are not on disk; "
                                   f"the screen fetches them as it starts")
        elif absent == [name]:
            state, why = WAITING, "weights are not on disk; the screen fetches them as it starts"
        elif absent:
            # NAME WHAT IS MISSING. "not ready" without the id sends whoever
            # reads it back to the server log to find out what to fetch.
            state, why = WAITING, (
                f"needs {', '.join(absent)}, which its config or its runner names and "
                f"nothing has fetched; the screen fetches them as it starts")
        else:
            state, why = READY, f"evals.run --modality {lane} --screen"
        out.append({**row, "state": state, "why_not": why, "candidate": spec,
                    "modality": lane})
    return out


def gateway_routes(config=None) -> tuple[set[str], str]:
    """The alias names the gateway will accept, and the upstream behind them.

    LiteLLM validates the request's `model` against its configured aliases and
    answers HTTP 400 for anything else. mlx_lm.server, which sits behind it,
    treats the name as a live repo id and swaps to it. So a DISCOVERED text
    candidate -- which is always a repo id and never an alias -- has to reach
    the upstream directly or it is refused before a token is generated.
    """
    from harness import gateway, serving

    data = gateway.load(config)
    names, named, mlx_base = set(), "", ""
    for entry in data.get("model_list") or []:
        if entry.get("model_name"):
            names.add(str(entry["model_name"]).strip().lower())
        base = str((entry.get("litellm_params") or {}).get("api_base", ""))
        if not base:
            continue
        if entry.get(serving.HOT_SWAP_KEY):
            named = named or base
        # Only mlx_lm.server loads a repo id it was never configured with.
        elif not mlx_base and serving.engine_at(base, data=data) == serving.DEFAULT:
            mlx_base = base
    return names, named or mlx_base


def upstream_of(alias: str, config=None) -> str:
    """The repo id an alias resolves to, or "" if it is not an alias.

    A PAIRED RUN HAS ONE GATEWAY AND TWO CANDIDATES. When the challenger is a
    repo id the whole run goes to mlx_lm.server, which has never heard of
    `q3-4b`, so the INCUMBENT then scores 0 of 27 and the run has no control.
    The config already maps every alias to the upstream behind it; the
    incumbent travels as that.

    `openai/` is LiteLLM's provider prefix, not part of the id.
    """
    from harness import gateway, serving

    want = (alias or "").strip().lower()
    if not want:
        return ""
    from harness import methods
    try:
        wrapped = methods.parse(alias)
    except ValueError:
        wrapped = None
    if wrapped is not None:
        # A method wrapper travels intact; only the alias inside it is the gateway's. #2432.
        inner = upstream_of(wrapped.base, config)
        return wrapped.method.compose(inner, *wrapped.args) if inner else ""
    data = gateway.load(config)
    for entry in data.get("model_list") or []:
        if str(entry.get("model_name", "")).strip().lower() != want:
            continue
        params = entry.get("litellm_params") or {}
        model = gateway.strip_provider(str(params.get("model", "")))
        if model and serving.engine_at(str(params.get("api_base", "")), data=data) == serving.LLAMACPP:
            # mlx_lm.server reads a router stem as a hub repo it cannot find offline; the stem goes to the router. #1656.
            return f"{LLAMACPP_PREFIX}{model}"
        return model
    return ""


def routed_gateway(model: str, config=None) -> str:
    """The `--gateway` value for this candidate, or "" for the default.

    An alias the gateway knows goes through the gateway. A repo id does not:
    it goes to the upstream that can hot-swap to it.

    RETURNS THE FORM `--gateway` WANTS. It used to return the config's own
    `.../v1` base and leave the caller to strip it, which argv() did and
    _measure_and_adopt did not: every request became /v1/v1/chat/completions
    and 404'd, so the measure scored BOTH candidates 0/27. A transform that
    only one of two callers performs is the same defect as two spellings of a
    name. #223.
    """
    from harness import methods
    model = methods.base_of(model) or model
    if (model or "").startswith("repair:"):
        model = model.partition(":")[2].partition(",")[0].strip()
    names, base = gateway_routes(config)
    if (model or "").strip().lower() in names:
        return ""
    if ":" in (model or ""):
        # An engine spec (nimble:, decider:, llamacpp:, ...) sends no request to the gateway. #1660.
        return ""
    from harness import gguf
    if gguf.fetched(model or "") or gguf.hub_stem(model or ""):
        return ""
    if "/" not in (model or ""):
        return ""
    return base.rsplit("/v1", 1)[0]


def argv(row: dict, outdir=None) -> list[str]:
    """The exact command a screen runs. A few cases, one repeat, no quality
    metrics: the screen answers whether it runs, and a metric here would invite
    ranking a screen against a measurement."""
    from harness import runner_gaps
    out = [*runner_gaps.launcher([row["candidate"]], [sys.executable or "python"], row["modality"]), "-m", "evals.run",
           "--modality", row["modality"],
           "--screen", "--repeat", "1", "--candidates", row["candidate"]]
    upstream = routed_gateway(row.get("candidate") or row.get("name") or "")
    if upstream:
        out += ["--gateway", upstream]
    if outdir:
        out += ["--out", str(outdir)]
    return out




def deadline_s(candidate: str, modality: str | None = None) -> float | None:
    """The longest a screen of this candidate may run: its cases at the engine's derived clock and their reruns (#708, #1256); for a served LLM, one cold load plus its cases at the lane's reply allowance (#2146); None when nothing bounds it. #705."""
    from harness import engine_timeout, engines
    from evals.run import DS4_KIND, LLAMACPP_KIND, VLLM_KIND, kind_of, screen_cap
    if candidate.partition(":")[0] not in engines.names():
        if kind_of(candidate) not in ("gateway", LLAMACPP_KIND, VLLM_KIND, DS4_KIND):
            return None
        return llm_deadline_s(modality, screen_cap(modality))
    try:
        engine = engines.resolve(candidate)
    except ValueError:
        return None
    return engine_timeout.for_cases(engine, screen_cap(modality))


def llm_deadline_s(modality: str | None, cases: int) -> float:
    """One cold load, then `cases` requests each at the clock its lane's reply budget (or an agent case) allows."""
    from harness import completion
    from evals.core import AGENT_MODALITIES, CRAFT_MODALITIES, REPO_MODALITIES
    from evals.runners import agent
    each = completion.timeout_for(completion.budget(modality) or completion.MAX_TOKENS)
    if modality in AGENT_MODALITIES | CRAFT_MODALITIES | REPO_MODALITIES:
        each = max(each, agent.CASE_TIMEOUT_S)
    return completion.LOAD_TIMEOUT_S + cases * each


class Verdict(NamedTuple):
    """A screen's verdict, with why as a column rather than a sentence. #408."""
    outcome: str
    detail: str
    reason: str
    until: str = ""
    failure_class: str = ""


def wrong_run(summary: dict | None, candidate: str, key: str = "") -> str:
    """Why this receipt is another candidate's, or "". #282."""
    if not summary or not candidate:
        return ""
    if row_for(summary, candidate, key) is not None:
        return ""
    return (f"the receipt names {', '.join(sorted(summary))} rather than "
            f"{candidate}, so it is not this run's")


def row_for(summary: dict | None, candidate: str,
            key: str = "") -> dict | None:
    """This candidate's summary row, under the key its runner wrote. #407."""
    if not summary:
        return None
    if not key:
        from harness import candidates
        key = candidates.key_of(candidate)
    return (summary[key] or {}) if key and key in summary else None


def _no_better_than_silence(summary: dict) -> str:
    """Why a claims screen's passes are an always-empty reply's, else "": balanced must beat that control. #791."""
    from harness.checks import claims
    for row in summary.values():
        got = (row.get("metrics") or {}).get("claims_balanced")
        if got is not None and got > claims.balanced(0.0, 1.0):
            return ""
    if any("claims_balanced" in (row.get("metrics") or {}) for row in summary.values()):
        return f"its claims_balanced is no better than an always-empty reply's {claims.balanced(0.0, 1.0):g}"
    return ""


def why_nothing_passed(summary: dict | None, candidate: str,
                       key: str = "") -> str:
    """The checker's own reason for failing, or "". #281."""
    rows = row_for(summary, candidate, key) or {}
    failures = [str(f) for f in (rows.get("failures") or []) if f]
    return "; ".join(failures)[:300]


#: The package whose version decides what a process engine can load. #385.
ENGINE_RUNTIMES = {"mflux": "mflux", "diffusers": "diffusers",
                   "diffusers-video": "diffusers", "acestep": "ace-step",
                   # The audio server's runtime, as scripts/versions.sh pins it. #408.
                   "tts": "mlx-audio", "stt": "mlx-audio",
                   # The hf-task venv's own copies, keyed by venv in machine.versions. #950.
                   "hf-ocr": "hf-task/transformers", "rerank": "hf-task/sentence-transformers",
                   "embed": "hf-task/sentence-transformers", "hf-pii": "hf-task/transformers",
                   # Its checkout's commit date, which machine.versions records. #611.
                   "ds4": "ds4"}
LOAD_RUNTIME = "mlx-lm"


def engine_runtime(candidate: str) -> str:
    head = candidate.partition(",")[0].partition(":")[0].strip()
    return ENGINE_RUNTIMES.get(head, "")


def _installed(pkg: str) -> str:
    """The recorded version of pkg on this machine, "0" when absent. #415."""
    from harness import memory_store as ms
    return ms.this_machine().get("versions", {}).get(pkg) or "0"


def load_until(candidate: str = "", evidence: str = "", card=None, cls: str = "") -> str:
    """The predicate that reopens a load failure: what its cause lacks, else a newer runtime. #950."""
    if candidate.startswith(LLAMACPP_PREFIX) or reasons.llamacpp_alias(evidence):
        return f"version:llama.cpp>{_installed('llama.cpp')}"
    from harness import runner_gaps
    runtime = engine_runtime(candidate) or LOAD_RUNTIME
    return (runner_gaps.cause_until(cls, evidence, candidate, card)
            or f"version:{runtime}>{_installed(runtime)}")


def _sentence(cls: str, why: str, limit: str) -> str:
    tail = f": {why}" if why else ""
    if cls == reasons.KILLS_SERVER:
        return f"its screens kill the shared model server on this runtime version{tail}"
    if cls == reasons.LOAD_FAILED_RUNTIME:
        return f"the installed runtime could not load it{tail}"
    if cls == reasons.MISSING_PACKAGE:
        return f"the runner's environment is missing a package its library imports{tail}"
    if cls == reasons.ATTACHMENT:
        return f"a speculative-decoding drafter: it loads only beside its target model{tail}"
    if cls == reasons.LOAD_FAILED_FILE:
        return f"the file is malformed, its header disagrees with itself{tail}"
    if cls == reasons.LOAD_LOG_UNREAD:
        return f"not screened: llama-server failed to load it and no load log says why{tail}"
    if cls == reasons.SHORT_COPY:
        return f"not screened: our copy is shorter than its header says; refetch{tail}"
    if cls == reasons.INCOMPLETE_COPY:
        return f"not screened: our snapshot lacks files its runner opens; refetch{tail}"
    if cls == reasons.LOAD_FAILED_LAYOUT:
        return f"needs its own runner: the stock loader could not assemble it{tail}"
    if cls == reasons.GPU_FAULT:
        return f"the GPU faulted running it on this machine{tail}"
    if cls == reasons.BACKEND_FAULT:
        return f"the MPS backend aborted running it{tail}"
    if cls == reasons.BLANK_OUTPUT:
        return f"it rendered a blank canvas, a numeric fault in the runtime rather than the model's content{tail}"
    if cls == reasons.DEGENERATE:
        return f"its replies looped or collapsed until the token budget cut them{tail}"
    if reasons.CLASSES[cls][1] == reasons.LIMIT:
        return (f"stopped at a limit this harness chose"
                f"{f' ({limit})' if limit else ''}{tail}")
    if reasons.CLASSES[cls][1] == reasons.HARNESS:
        return (f"not screened: {cls}. The harness could not deliver the "
                f"request, which says nothing about the candidate{tail}")
    return f"it ran and passed nothing{tail}"


def kills_server(kills: int, runtime: str, version: str) -> Verdict:
    """A candidate whose screens killed the shared server `kills` times on one runtime version: declined until it moves. #1544."""
    why = f"{kills} of its screens ended with the server dead on {runtime} {version}"
    return Verdict("declined", _sentence(reasons.KILLS_SERVER, why, ""), reasons.RUNTIME,
                   f"version:{runtime}>{version}", reasons.KILLS_SERVER)


def decide_class(cls: str, why: str = "", candidate: str = "",
                 limits=(), facts: dict | None = None, evidence: str = "", card=None) -> Verdict:
    """The verdict a failure class means, with its reason and until; `evidence` is the failure text when `why` is not. #408, #950."""
    got, reason = reasons.CLASSES[cls]
    stem, refused = reasons.plan_refusal(" ".join(x for x in (why, evidence) if x))
    if stem and got == "declined":
        # Our own plan refused it before any load, so it waits on a plan that serves the stem, never llama.cpp. #1047.
        return Verdict(got, f"not served: this harness's llama-server plan refused it before any load: {refused}",
                       reason, f"plan:{stem}", cls)
    limit = sorted(limits)[0] if limits else ""
    until = ""
    if reason == reasons.RUNTIME:
        until = load_until(candidate, " ".join(x for x in (why, evidence) if x), card, cls)
    elif reason == reasons.LIMIT and limit:
        until = f"limit:{limit}"
    elif cls == reasons.GPU_FAULT and (facts or {}).get("memory_gb"):
        until = f"memory_gb:>{float(facts['memory_gb']):.0f}"
    return Verdict(got, _sentence(cls, why, limit), reason, until, cls)


def cases_needed(rate: float, miss: float = 0.05) -> int:
    """How many cases a screen needs so a model passing each at `rate` fails them all with chance under `miss`. #691."""
    import math
    if rate >= 1.0:
        return 1
    return max(1, math.floor(math.log(miss) / math.log(1.0 - rate)) + 1)


#: The chance a model as good as the lane's incumbent passes at least one screen case. #691.
SCREEN_CONFIDENCE = 0.95


def incumbent_draws(lane: str, conn) -> dict[str, list[int]]:
    """The served incumbent's measure draws per case, found by its candidates row and the keys its rows carry, never a spelling. #691."""
    from harness import power, winners
    cid = winners.served_ids(conn).get(lane)
    if cid is None:
        return {}
    return power.served_profile(conn, lane, cid=cid, on_metric=False)[0]


def incumbent_measure(lane: str, case_ids, conn=None) -> tuple[float, bool]:
    """(the incumbent's mean stored pass rate on these cases, whether any row measured it); unmeasured is power.UNSEEN, said on stderr. #691."""
    import sys

    from harness import power, runs
    draws: dict = {}
    try:
        with runs.store(conn) as c:
            draws = incumbent_draws(lane, c)
    except Exception as exc:  # noqa: BLE001 - no store reads as no measurement
        print(f"screen: could not read the {lane} incumbent's rows: {exc}", file=sys.stderr)
        draws = {}
    if not draws:
        print(f"screen: the {lane} incumbent's pass rate is unmeasured (no stored measure rows); "
              f"the screen count assumes {power.UNSEEN:g}", file=sys.stderr)
        return power.UNSEEN, False
    rates, _ = power.rates_from(draws, list(case_ids))
    return (sum(rates.values()) / len(rates) if rates else power.UNSEEN), True


def incumbent_rate(lane: str, case_ids, conn=None) -> float:
    """The incumbent's mean stored pass rate on these cases, unmeasured ones filled as power.rates_from does. #691."""
    return incumbent_measure(lane, case_ids, conn)[0]


#: The lanes whose screen runs at a shrunk size, so no stored incumbent cell is theirs. #691, #2166.
MEDIA_LANES = ("image", "video")
#: The engines whose screen runs at a shrunk size, so a zero-pass waits on the screen size. #691.
MEDIA_ENGINES = frozenset(spec.partition(":")[0] for lane in MEDIA_LANES
                          for spec in LANE_CANDIDATES[lane])


def screen_limit(candidate: str = "") -> str:
    """The screen limit a zero-pass waits on when its receipt names no screen_until (written before it did). #691."""
    from harness import knobs
    name = "screen_size" if candidate.partition(":")[0] in MEDIA_ENGINES else "screen_cases"
    value = knobs.limits().get(name)
    return f"limit:{knobs.limit(name, value, 'pixels' if name == 'screen_size' else 'cases')}" if value is not None else ""


#: The note a degenerate screen carries, since a loop may be the sampler this harness sent. #955.
SAMPLER_CHECK = ("check the receipt's sampler against the model card's recommended settings "
                 "(temperature, repetition or presence penalty) before reading this as the model's")


#: Corpus WER over the screen's clips a model that ran and transcribed stays under; exact words are the measure's question. #1007.
SCREEN_MAX_WER = 0.5
#: Lanes whose screen asks only for a plausible transcript, since their cases pass on exact words. #1007.
WER_SCREENED = ("stt",)


def plausible_wer(summary: dict | None, lane: str, candidate: str = "", key: str = "") -> float | None:
    """The candidate's corpus WER over its screen clips when a WER-screened lane heard them plausibly, else None. #1007."""
    if (lane or "").strip().lower() not in WER_SCREENED or not summary:
        return None
    mine = [row_for(summary, candidate, key) or {}] if candidate else list(summary.values())
    rates = [float(r["metrics"]["wer"]) for r in mine
             if (r.get("metrics") or {}).get("wer") is not None and (r.get("metric_n") or {}).get("wer", 1)]
    if rates and max(rates) > SCREEN_MAX_WER:
        from harness import cuts
        cuts.cut("stt_screen_max_wer", f"{candidate or 'a model'}: corpus WER {max(rates):.2f} not read as working")
        return None
    return max(rates) if rates else None


def working(summary: dict, lane: str, candidate: str, key: str) -> str:
    """Why rows with no passing case still show the model working on its lane's metric, or ''; screen, reverify and verify share it. #701, #1007, #733, #1399."""
    # A decide case passes only when every field is right; a right field shows the model ran. #701.
    if any(float((v.get("metrics") or {}).get("decide_accuracy") or 0.0) > 0 for v in summary.values()):
        return "it answered decide fields correctly though no case was right in full"
    heard = plausible_wer(summary, lane, candidate, key)
    if heard is not None:
        return (f"it transcribed the screen at corpus WER {heard:.2f}, under the "
                f"{SCREEN_MAX_WER:g} plausibility limit, though no clip was word-perfect")
    return ""


def _raced(summary: dict, candidate: str, key: str, rows: int) -> Verdict:
    """A model that ran and passed a case: declined when its race against the incumbent's stored cells found it futile, else screened. #2166."""
    from harness import knobs, screen_race
    mine = [row_for(summary, candidate, key) or {}] if candidate else list(summary.values())
    race = next((r[screen_race.KEY] for r in mine if r.get(screen_race.KEY)), None)
    if race is None:
        return Verdict("screened", f"{rows} case(s) passed a screen", reasons.CANDIDATE)
    said = (f"{rows} case(s) passed a screen; raced {race['cases']} case(s) against the incumbent's stored cells: "
            f"gained {race['gained']:g}, lost {race['lost']:g}, P(beats it by {race['effect']:g}) {race['posterior']:.3f}")
    if race["decision"] == screen_race.DECLINE:
        until = f"limit:{knobs.limit('screen_futility', race['futility'], 'share')}"
        return Verdict("declined", f"{said}, under {race['futility']:g}", reasons.LIMIT, until, reasons.CONTENT_FAILED)
    return Verdict("screened", said, reasons.CANDIDATE)


def outcome(returncode: int, summary: dict | None, candidate: str = "",
            key: str = "", stderr_class: str = "",
            facts: dict | None = None, evidence: str = "", card=None, lane: str = "") -> Verdict:
    """A store verdict from one screen run, decided from failure classes.

    `broken` is TERMINAL and `screened` is not. A request the harness could
    not deliver is `queued`; a limit the harness chose, a runtime gap and a
    GPU fault are `declined` with an `until` that reopens them.
    `stderr_class` is the run's own stderr, classed once by the caller, and
    only counts when the run wrote no receipt; `evidence` is that stderr and
    `card` the candidate's card, which together choose a runtime gap's until.
    """
    if summary is None and stderr_class:
        return decide_class(stderr_class, candidate=candidate, facts=facts,
                            evidence=evidence, card=card)
    mismatch = wrong_run(summary, candidate, key) if candidate else ""
    if mismatch:
        return Verdict("queued", f"not screened: {mismatch}", reasons.HARNESS,
                       failure_class=reasons.HARNESS_ERROR)
    if returncode != 0:
        return Verdict("broken", f"the screen exited {returncode}",
                       reasons.CANDIDATE, failure_class=reasons.CRASHED)
    if not summary:
        return Verdict("broken", "the screen produced no rows",
                       reasons.CANDIDATE, failure_class=reasons.CRASHED)
    # THE SUMMARY SPELLS IT `passed`; reading `pass` recorded every pass broken.
    rows = sum(int(v.get("passed", 0)) for v in summary.values())
    silent = _no_better_than_silence(summary)
    if rows and not silent:
        return _raced(summary, candidate, key, rows)
    shown = working(summary, lane, candidate, key)
    if shown:
        return Verdict("screened", shown, reasons.CANDIDATE)
    mine = ([row_for(summary, candidate, key) or {}] if candidate
            else list(summary.values()))
    cls = reasons.first(c for r in mine for c in (r.get("failure_classes") or {}))
    why = silent or (why_nothing_passed(summary, candidate, key) if candidate else "")
    limits = [lim for r in mine for lim in (r.get("limits") or [])]
    if cls in ("", reasons.CONTENT_FAILED, reasons.DEGENERATE):
        # A few cases at screen settings is not enough to call a candidate broken. #691.
        until = next((r["screen_until"] for r in mine if r.get("screen_until")), "")
        caveat = next((r["screen_caveat"] for r in mine if r.get("screen_caveat")), "")
        if cls == reasons.DEGENERATE:
            # A loop is often our sampler's (greedy, no repetition penalty), not the model's. #955, #921.
            caveat = "; ".join(c for c in (caveat, SAMPLER_CHECK) if c)
        why = f"{why}; {caveat}" if why and caveat else (why or caveat)
        return Verdict("declined", _sentence(cls or reasons.CONTENT_FAILED, why, ""), reasons.LIMIT,
                       until or screen_limit(candidate), cls or reasons.CONTENT_FAILED)
    return decide_class(cls, why, candidate, limits, facts, card=card)
