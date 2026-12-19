"""Run the eval suite and print a comparison.

    uv run python -m evals.run --modality svg --candidates mlx-community/Qwen2.5-1.5B-Instruct-4bit,mlx-community/Qwen2.5-0.5B-Instruct-4bit
    uv run python -m evals.run --modality image \
        --candidates mflux:flux2-klein-4b,mflux:z-image-turbo

Artifacts and results.json land in $LOCALHARNESS_HOME/runs/<stamp>-<modality>/
unless --out says otherwise.

A candidate is either a gateway alias (text modalities) or an engine spec
(anything that runs as a process). Which one it is decides the runner, and a
candidate is only handed the cases it can actually run: giving mflux an SVG
case produces a failure row that says nothing about mflux.

Sequenced by candidate, never interleaved: mlx_lm.server hot-swaps models per
request, so alternating between two aliases pays a model load on every case and
measures disk speed instead of the model.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import io
import json
import os
import sys
import time
from pathlib import Path

from harness import atomic_file, audio, completion, context, delegate, ds4, env, knobs, paths, reasons, router, run_state, screen_race
from harness.engines import Engine, names as engine_names, parse_options, resolve
from harness.checks import speech as speech_check

from dataclasses import replace

from evals.core import (AGENT_MODALITIES, CRAFT_MODALITIES, MODALITIES, REPO_MODALITIES, TEXT_MODALITIES,
                        TEXT_SUFFIX, TRAJECTORY_SUFFIX, Case,
                        Receipt, cases_digest, comparable, direction_of,
                        ece_withheld, summarize)
from evals import code_anchor, core, environment, private, watch
from evals.runners.base import RunnerError
from evals.runners.process import ProcessRunner
from evals.runners.chain import ChainRunner
from evals.runners.repair import RepairRunner
from evals.runners.speech import SpeechRunner
from evals.runners.omnisvg import DEFAULT_CANDIDATES, OmniSVGRunner
from evals.runners.text import CompletionRunner
from evals.runners.transcription import TranscriptionRunner

ROOT = Path(__file__).resolve().parent
ALL_MODALITIES = sorted(MODALITIES)


#: READ FROM THE BUILDER TABLE, not restated. This was a hand-written tuple of
#: three and `diffusers` was not in it, so kind_of("diffusers:org/m") answered
#: `gateway` and an image spec was routed to the TEXT gateway. The engine has
#: been registered in harness/engines.py since the CUDA machine was brought up
#: and had never once reached a ProcessRunner, on any machine. Fourth copy of
#: "which engines exist" in this repo; RULE #237 says the fix is a read, not
#: more care.
PROCESS_ENGINES = tuple(sorted(engine_names()))
#: The svg lane's second METHOD: draw a raster, then vectorize it. Written as
#: `trace:<engine spec>` so the engine underneath stays the ordinary spec.
TRACE_PREFIX = "trace"
#: Every method, trace among them, lives in harness/methods.py. #576.
from harness import harnesses, methods, models  # noqa: E402
# candidate prefix -> vector.TRACE_PRESETS key
TRACE_PREFIXES = methods.TRACE_PRESETS
#: Generate, check, repair. A WORKFLOW rather than a model: `<model>` and
#: `repair:<model>` are different products. See evals/runners/repair.py.
REPAIR_PREFIX = "repair"
REPAIR_OPTIONS = {"attempts"}
#: The svg lane's THIRD method: a model that emits draw commands as tokens.
#: `omnisvg:4B` -- a size, not an engine spec, because the weights it needs
#: are two fixed repos rather than anything the caller chooses.
OMNISVG_PREFIX = "omnisvg"
#: A frontier model through headless Claude Code (#359): `claude-code:claude-opus-5-5`.
CLAUDE_CODE_PREFIX = "claude-code"
#: Draws per case of a claude-code arm when --repeat is not given: replicates within a task. #995.
ARM_REPEAT = 3
OMNISVG_OPTIONS = {"candidates"}
#: Two-stage image workflows, named for their second stage. See
#: evals/runners/chain.py -- this is the ComfyUI vocabulary mflux already ships.
from evals.runners.chain import STAGES as CHAIN_STAGES  # noqa: E402
TTS_OPTIONS = {"voice", "ref_audio", "lang_code", "ear"}
STT_OPTIONS = {"backend", "language"}


#: A GGUF file by stem, sent straight to llama-server. #295.
from harness.serving import DS4_PREFIX, LLAMACPP_PREFIX, TEMPLATE_KEYS, VLLM_PREFIX  # noqa: E402

LLAMACPP_KIND = LLAMACPP_PREFIX.rstrip(":")
#: Cactus-Compute/needle3 through its own CLI; decide and agent lanes. #312.
from harness.needle import LANES as NEEDLE_LANES, PREFIX as NEEDLE_KIND  # noqa: E402
#: A model served by vLLM on its own port. #310.
VLLM_KIND = VLLM_PREFIX.rstrip(":")
#: One of antirez/ds4's own GGUFs through ds4-server. #611.
DS4_KIND = DS4_PREFIX.rstrip(":")
#: Kinds a text server answers through serving.route.
TEXT_KINDS = ("gateway", LLAMACPP_KIND, VLLM_KIND, DS4_KIND)


def kind_of(candidate: str) -> str:
    """process, tts, or gateway. The prefix decides, so a typo in the rest of
    the spec is reported as a bad spec rather than silently becoming a model
    name the gateway has never heard of."""
    head = candidate.split(":", 1)[0].split(",", 1)[0].strip()
    if head in PROCESS_ENGINES:
        return "process"
    if head in ("tts", "stt"):
        return head
    if head in methods.REGISTRY:
        return head
    if head == OMNISVG_PREFIX:
        return OMNISVG_PREFIX
    if head == REPAIR_PREFIX:
        return REPAIR_PREFIX
    if head == CLAUDE_CODE_PREFIX:
        return CLAUDE_CODE_PREFIX
    if head in CHAIN_STAGES:
        return "chain"
    if head in (LLAMACPP_KIND, VLLM_KIND, DS4_KIND, NEEDLE_KIND):
        return head
    return "gateway"


def modality_of(candidate: str) -> str | None:
    """The one modality this candidate can run, or None for text candidates,
    which can run all of them."""
    kind = kind_of(candidate)
    if kind in ("tts", "stt"):
        return kind
    if kind in methods.REGISTRY:
        # A trace answers svg cases while its engine makes images; a text method
        # answers whatever its base answers.
        return methods.REGISTRY[kind].modality or modality_of(methods.base_of(candidate))
    if kind == OMNISVG_PREFIX:
        return "svg"
    if kind in (REPAIR_PREFIX, CLAUDE_CODE_PREFIX):
        # A text candidate wearing a loop: it runs every text lane, same as
        # the model it wraps.
        return None
    if kind == "chain":
        return "image"
    if kind == NEEDLE_KIND:
        return "decide"
    if kind == "process":
        engine = engine_for(candidate)
        return engine.modality if engine else None
    return None


def language_of(candidate: str) -> str | None:
    """The language a speech candidate can be measured in, or None for the
    lanes that have no language at all.

    For tts it is the EAR's language, not the model's: a French sentence can
    only be scored by a transcriber that speaks French, so the two are the same
    constraint rather than two settings that happen to agree.
    """
    kind = kind_of(candidate)
    if kind not in ("tts", "stt"):
        return None
    options = _options_of(candidate)
    if kind == "stt":
        return options.get("language") or "en"
    _, _, language = options.get("ear", "server").partition(":")
    return language.strip() or "en"


def _options_of(candidate: str) -> dict:
    """The key=value tail of a candidate spec, or {} if it does not parse.

    Selection must not raise: a bad spec is reported by build_runner, with the
    full message, rather than here as a filtering accident.
    """
    _, _, rest = candidate.partition(":")
    _, _, optstr = rest.partition(",")
    try:
        return parse_options(optstr, candidate)
    except ValueError:
        return {}


def engine_for(candidate: str) -> Engine | None:
    try:
        return resolve(candidate)
    except ValueError:
        return None


def _speech_runner(candidate: str, outdir: Path | None) -> SpeechRunner:
    _, _, rest = candidate.partition(":")
    model, _, optstr = rest.partition(",")
    try:
        options = parse_options(optstr, candidate)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    unknown = set(options) - TTS_OPTIONS
    if unknown:
        raise SystemExit(f"unknown tts option(s) {', '.join(sorted(unknown))}; "
                         f"allowed: {', '.join(sorted(TTS_OPTIONS))}")
    if not model:
        raise SystemExit("a tts candidate needs a model, e.g. "
                         "tts:mlx-community/Kokoro-82M-bf16,voice=am_adam")
    if outdir is None:
        raise SystemExit(f"{candidate} writes audio; pass --out")
    ref = options.get("ref_audio", "")
    if ref and not Path(ref).exists():
        # Cloning is the slow lane. Finding the typo forty cases in is the
        # expensive way to find it.
        raise SystemExit(f"{candidate}: no reference audio at {ref}")
    try:
        # Only Kokoro has a voice table; a candidate may legitimately name none.
        # ONLY KOKORO HAS A VOICE TABLE, so "" is right for everything else --
        # bm_george sent to Qwen3-TTS or Marvis is a Kokoro name on a model that
        # has never heard of it. But "" for KOKORO means the server falls back
        # to af_heart, which this machine does not have cached, and the stream
        # dies mid-body. So the default applies to Kokoro and nothing else.
        # Issue #195.
        voice = options.get("voice")
        if voice is None:
            voice = audio.DEFAULT_KOKORO_VOICE if is_kokoro(model) else ""
        return SpeechRunner(model=model, outdir=outdir,
                            voice=voice,
                            ref_audio=ref or None,
                            lang_code=options.get("lang_code", ""),
                            ear=options.get("ear", "server"))
    except ValueError as exc:
        # A bad ear is a bad candidate string, not a traceback.
        raise SystemExit(f"{candidate}: {exc}") from exc


def _transcription_runner(candidate: str) -> TranscriptionRunner:
    _, _, rest = candidate.partition(":")
    model, _, optstr = rest.partition(",")
    model = model.strip()
    try:
        options = parse_options(optstr, candidate)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    unknown = set(options) - STT_OPTIONS
    if unknown:
        raise SystemExit(f"unknown stt option(s) {', '.join(sorted(unknown))}; "
                         f"allowed: {', '.join(sorted(STT_OPTIONS))}")
    if not model:
        raise SystemExit("an stt candidate needs a model, e.g. "
                         "stt:mlx-community/parakeet-tdt-0.6b-v2")
    try:
        return TranscriptionRunner(
            model=model,
            backend=options.get("backend", "server"),
            language=options.get("language", ""))
    except ValueError as exc:
        # A bad backend is a bad candidate string, and gets the same treatment
        # as a bad engine spec: named before the corpus runs, not a traceback.
        raise SystemExit(f"{candidate}: {exc}") from exc


def is_kokoro(model: str) -> bool:
    """Does this model use Kokoro's voice table?

    The voice names are Kokoro's own, so they are meaningful for Kokoro and
    meaningless anywhere else. Issue #195.
    """
    return "kokoro" in model.lower()


def text_candidate(candidate: str) -> bool:
    """A text server answers it: a text spec, or a method over one. #576."""
    if kind_of(candidate) in TEXT_KINDS:
        return True
    base = methods.base_of(candidate)
    return bool(base) and kind_of(base) in TEXT_KINDS


def text_spec(candidate: str) -> str:
    """The text spec under a candidate, for the server it reaches."""
    return methods.base_of(candidate) or candidate


def method_receipts(specs: dict) -> dict:
    """receipt key -> the method and the base it composed over, for each method spec. #576."""
    out = {}
    for key, spec in specs.items():
        try:
            got = methods.parse(spec)
        except ValueError:
            got = None
        if got is not None:
            out[key] = {"spec": spec, "method": got.method.name,
                        "args": list(got.args), "base": got.base}
            if got.method.extra.get("digest"):
                out[key]["template"] = got.method.extra["digest"]
    return out


def resolved_models(specs: dict, config=None) -> dict:
    """receipt key -> the model id each text candidate resolved to now, for the receipt. #670."""
    return {key: models.resolve(text_spec(spec), config) for key, spec in specs.items()
            if text_candidate(spec)}


def greedy(candidates: list[str]) -> list[str]:
    """Pin text candidates to temperature 0, so a screen is one fixed draw. #308."""
    out = []
    for c in candidates:
        if (text_candidate(c)
                and "temperature" not in parse_options(c.partition(",")[2], c)):
            c = f"{c},temperature=0"
        out.append(c)
    return out


def effective_sampling(modality: str, candidates: list[str]) -> dict:
    """What this run actually asked for, per modality.

    The receipt used to record completion.SAMPLING verbatim, which is the
    SHIPPED table rather than what the run used. A candidate carrying
    `temperature=0.7` produced a receipt identical to one at the default, so
    comparable() answered "same exam" and two temperatures would rank in one
    table. Issue #90.

    The default falls through per modality exactly as complete_with_usage
    resolves it, so a run with no overrides records what it always recorded.
    """
    out = {m: dict(v) for m, v in sorted(completion.SAMPLING.items())}
    seen: dict[str, dict] = {}
    for m in sorted({modality} | set(out)):
        if m and m != "all":
            out.setdefault(m, {})
            out[m].setdefault("temperature", completion.DEFAULT_TEMPERATURE)
    for candidate in candidates:
        if not text_candidate(candidate):
            continue
        _, _, optstr = candidate.partition(",")
        if not optstr:
            continue
        for key, value in parse_options(optstr, candidate).items():
            if kind_of(candidate) == DS4_KIND and key in ds4.OPTIONS:
                continue  # the server's launch, on the receipt as `launch`. #611.
            if key in TEMPLATE_KEYS:
                continue  # sent as chat_template_kwargs, on the receipt as `template`. #921.
            try:
                value = float(value)
            except ValueError:
                pass
            seen.setdefault(key, {}).setdefault(value, []).append(candidate)
            out.setdefault(modality, {})[key] = value
    # ONE RECEIPT DESCRIBES ONE RUN. Candidates disagreeing on a sampling knob
    # would leave the receipt recording whichever was parsed last, and
    # comparable() treats sampling as an axis precisely because two values are
    # two exams. Refuse rather than record a number that was true of a third of
    # the run. Issue #90.
    for key, values in sorted(seen.items()):
        if len(values) > 1:
            spread = "; ".join(f"{v} ({', '.join(c)})"
                               for v, c in sorted(values.items(), key=str))
            raise SystemExit(
                f"candidates disagree on {key}: {spread}. Two values are two "
                f"exams, so run them separately and compare the results.")
    return out


def effective_template(modality: str, candidates: list[str]) -> dict:
    """The chat-template kwargs this run sends, per modality: the shipped table, then what the specs name. #921."""
    from harness import serving
    out = {m: dict(v) for m, v in sorted(completion.TEMPLATE.items())}
    seen: dict[str, dict] = {}
    for candidate in candidates:
        if not text_candidate(candidate) or kind_of(candidate) == DS4_KIND:
            continue
        try:
            got = serving.template_options(candidate.partition(",")[2], candidate)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        for key, value in got.items():
            seen.setdefault(key, {}).setdefault(value, []).append(candidate)
            out.setdefault(modality, {})[key] = value
    texts = [c for c in candidates if text_candidate(c) and kind_of(c) != DS4_KIND]
    for key, values in sorted(seen.items()):
        if len(values) > 1 or sum(map(len, values.values())) < len(texts):
            raise SystemExit(f"candidates disagree on {key}: two settings are two exams, so run "
                             f"them separately and compare the results")
    return out


def sent_requests(planned: list) -> dict:
    """receipt key -> each distinct request its runner sent: max_tokens, sampler, template kwargs, system digest. #921."""
    out = {}
    for _, runner, _ in planned:
        traced = _traced(runner)
        if traced is not None and traced.sent:
            out[runner.candidate] = [dict(r) for r in traced.sent]
    return out


def server_sampling(specs: dict) -> dict:
    """receipt key -> the sampler its llama-server defaults a request's unnamed keys to. #921."""
    out = {}
    for key, spec in specs.items():
        if not text_candidate(spec):
            continue
        try:
            got = context.served_sampler(text_spec(spec))
        except Exception:  # noqa: BLE001 - a receipt must not fail a finished run
            got = {}
        if got:
            out[key] = got
    return out


def run_budget(modality: str, asked: int | None, candidates=(), harness: str = "patch") -> int:
    """The reply budget a run records: the one it was given, else its candidates' derived cap; 0 where no text is generated. #628, #1352."""
    return reply_budget(modality, asked, candidates, harness)[0]


def reply_budget(modality: str, asked: int | None, candidates=(), harness: str = "patch") -> tuple[int, dict]:
    """(the reply budget a run records, spec -> the cap it came from); a run of no candidate or another harness asks at its lane's. #1352."""
    if asked is not None and int(asked) < 1:
        raise SystemExit(f"--max-tokens must be at least 1, not {asked}")
    lane = completion.budget(modality)
    if modality != "all" and not lane:
        return 0, {}
    if asked is not None:
        return int(asked), {}
    if modality == "all" or harness != "patch" or not candidates:
        return lane, {}
    from harness import reply_cap
    return reply_cap.budget_for(modality, candidates)


def reply_caps(specs: dict, caps: dict) -> dict:
    """receipt key -> the cap its model derived, for the receipt; a screen's greedy spec keys by its base model. #1352."""
    from harness import convertible
    by = {convertible.base_of(s): c for s, c in caps.items()}
    return {key: by[b] for key, spec in specs.items() if (b := convertible.base_of(spec)) in by}


def run_ladder(modality: str, asked: str | None) -> tuple[int, ...]:
    """The budget ladder a run climbs: none unless asked, the lane's when asked bare. #668."""
    if asked is None or not completion.ladder(modality):
        return ()
    if asked == "default":
        return completion.ladder(modality)
    try:
        rungs = tuple(int(part.strip()) for part in asked.split(","))
    except ValueError:
        raise SystemExit(f"--budget-ladder takes comma-separated token counts, not {asked!r}") from None
    if len(rungs) < 2 or rungs[0] < 1 or any(b <= a for a, b in zip(rungs, rungs[1:])):
        raise SystemExit(f"--budget-ladder needs two or more budgets of at least 1, smallest "
                         f"first, not {asked!r}")
    return rungs


def rungs_for(ladder: tuple[int, ...], ctx: int | None, *texts: str, count=None,
              stop: int | None = None) -> tuple[int, ...]:
    """The ladder a case climbs: rungs past the served context less the prompt, or past the yield stop point,
    become that bound, so no rung past either is sent. #668, #1127."""
    room = delegate.cap(ctx, *texts, count=count) if ctx is not None else None
    if stop is not None:
        room = stop if room is None else min(room, stop)
    if room is None:
        return tuple(ladder)
    if room < 1:
        return tuple(ladder[:1])
    kept = [rung for rung in ladder if rung < room]
    if len(kept) < len(ladder):
        kept.append(room)
    return tuple(kept)


def set_budget(runner, max_tokens: int) -> None:
    """Point a runner, and any base a method wraps, at one reply budget. #668."""
    runner.max_tokens = int(max_tokens)
    base = getattr(runner, "base", None)
    if base is not None:
        set_budget(base, max_tokens)


def _served_tokens(base: str, model: str):
    """count(text) by the served tokenizer, asked for on first use; ValueError where there is none, so callers estimate. #692."""
    held: list = []

    def count(text: str) -> int:
        if not held:
            held.append(completion.token_counter(base, model))
        if held[0] is None:
            raise ValueError(f"{base} has no /tokenize")
        return held[0](text)
    return count


def set_served(runner, ctx: int | None, count=None) -> None:
    """Tell a text runner, and any base a method wraps, the context it is served at and its tokenizer. #692."""
    if hasattr(runner, "served_ctx") and runner.served_ctx is None:
        runner.served_ctx = ctx
    if hasattr(runner, "count") and runner.count is None:
        runner.count = count
    base = getattr(runner, "base", None)
    if base is not None:
        set_served(base, ctx, count)


def set_stop(runner, tokens: int | None) -> None:
    """Point a text runner, and any base a method wraps, at a yield stop point in generated tokens. #1127."""
    if hasattr(runner, "stop_tokens"):
        runner.stop_tokens = tokens
    base = getattr(runner, "base", None)
    if base is not None:
        set_stop(base, tokens)


def yield_point(lane: str, spec: str) -> dict:
    """The stop point a measured run of `spec` uses, from the stored rows; {} where the store cannot be read. #1127."""
    from harness import runs, yield_stop
    try:
        with runs.store() as conn:
            got = yield_stop.point(conn, lane, spec)
    except Exception as exc:  # noqa: BLE001 - no stop point means the reply runs to its budget
        print(f"  yield stop: the stored rows could not be read ({exc}); replies run to their budget", file=sys.stderr)
        return {}
    print(f"  yield stop: {yield_stop.said(got)}", flush=True)
    return got


def engine_timeouts(lane: str, planned) -> dict:
    """Set each engine runner's clock from this machine's stored cases; receipt key -> its basis. #708."""
    from harness import engine_timeout
    return {runner.candidate: got for _, runner, _ in planned
            if (got := engine_timeout.for_runner(runner, lane))}


def engine_reruns(clocks: dict, planned) -> dict:
    """`clocks` with each runner's reruns at its ceiling and the clock it ended on. #1256."""
    from harness import engine_timeout
    out = {k: dict(v) for k, v in clocks.items()}
    for _, runner, _ in planned:
        if runner.candidate in out and (got := engine_timeout.reran(runner)):
            out[runner.candidate].update(got)
    return out


def climb(runner, case: Case, rungs: tuple[int, ...]) -> core.Result:
    """Run `case` at each rung while its reply is cut off at the budget; the last row, with every attempt. #668."""
    attempts = []
    for rung in rungs:
        set_budget(runner, rung)
        row = runner.run(case)
        exhausted = row.failure_class == reasons.TOKEN_BUDGET_EXHAUSTED
        # A reply with no content and no usage spent the whole budget.
        tokens = (row.metrics or {}).get("completion_tokens") or (rung if exhausted else None)
        attempts.append({"max_tokens": rung, "tokens": tokens, "seconds": row.seconds,
                         "passed": bool(row.passed), "failure_class": row.failure_class})
        if row.passed or not exhausted:
            break
    row.attempts = attempts
    row.seconds = round(sum(a["seconds"] for a in attempts), 3)
    return row


def build_runner(candidate: str, gateway: str, outdir: Path | None,
                 adherence: str | None = None, modality: str = "",
                 max_tokens: int = 0, harness: str = "patch"):
    if modality in AGENT_MODALITIES | REPO_MODALITIES and harnesses.of(candidate):
        # A harness wraps the lane's own runner for its base, built the lane's way, so the exam and its isolation are the lane's.
        runner = methods.build(candidate, lambda spec: build_runner(spec, gateway, outdir, adherence, modality, max_tokens, harness), outdir)
    elif modality in AGENT_MODALITIES:
        runner = _agent_runner(candidate, gateway, max_tokens)
    elif modality in CRAFT_MODALITIES:
        runner = _craft_runner(candidate, gateway, max_tokens)
    elif modality in REPO_MODALITIES and harness == "repair":
        runner = _repo_repair_runner(candidate, gateway, max_tokens)
    elif modality in REPO_MODALITIES:
        runner = _repo_runner(candidate, gateway, max_tokens)
    else:
        runner = _build_runner(candidate, gateway, outdir, adherence, max_tokens)
    runner.spec = candidate
    return runner


def _agent_runner(candidate: str, gateway: str, max_tokens: int = 0):
    """A tool loop for a text candidate, or claude -p on the same sandbox. #474."""
    kind = kind_of(candidate)
    if kind == CLAUDE_CODE_PREFIX:
        from evals.runners.claude_agent import ClaudeAgentRunner
        model, ctx = claude_code_parts(candidate)
        if ctx != "none":
            raise SystemExit(f"{candidate}: the agent lane runs claude-code with no context yet")
        return ClaudeAgentRunner(model)
    if kind == NEEDLE_KIND:
        from evals.runners.needle import needle_agent_runner
        try:
            return needle_agent_runner(candidate)
        except (ValueError, RunnerError) as exc:
            raise SystemExit(f"{candidate}: {exc}") from None
    if kind not in TEXT_KINDS:
        raise SystemExit(f"{candidate} cannot drive a tool loop; the agent lane "
                         f"takes a text candidate or claude-code:<model>")
    from evals.runners.agent import AgentRunner, served_counter
    from harness import serving
    try:
        where = serving.route(candidate, gateway)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if getattr(where, "template", None):
        raise SystemExit(f"{candidate}: the agent lane sends no chat-template kwargs, so "
                         f"{', '.join(where.template)} would be recorded and not run (#921)")
    from harness import context
    return AgentRunner(where.base, candidate.partition(",")[0].strip(),
                       model=where.model, sampling=where.sampling or None,
                       served_ctx=context.served_ctx(candidate), max_tokens=max_tokens,
                       count=served_counter(where.base, where.model))


def _craft_runner(candidate: str, gateway: str, max_tokens: int):
    """The reference script replayed, or a text candidate as an MCP client of the run book's app. #1209."""
    from evals.runners import craft
    if candidate.strip() == craft.REFERENCE:
        return craft.ReplayRunner()
    if kind_of(candidate) not in TEXT_KINDS:
        raise SystemExit(f"{candidate} cannot drive a craft app; the craft lane takes a text candidate (Opus as "
                         f"the gateway's cloud alias) or {craft.REFERENCE}")
    from harness import context, serving
    try:
        where = serving.route(candidate, gateway)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if getattr(where, "template", None):
        raise SystemExit(f"{candidate}: the craft lane sends no chat-template kwargs, so "
                         f"{', '.join(where.template)} would be recorded and not run (#921)")
    from evals.runners.agent import served_counter
    return craft.CraftRunner(where.base, candidate.partition(",")[0].strip(), model=where.model,
                             sampling=where.sampling or None, served_ctx=context.served_ctx(candidate),
                             max_tokens=max_tokens, count=served_counter(where.base, where.model))


def claude_code_parts(candidate: str) -> tuple[str, str]:
    """(model, context spec) of `claude-code:<model>[,context=<spec>]`. #995."""
    model, _, optstr = candidate.partition(":")[2].partition(",")
    if not model.strip():
        raise SystemExit("claude-code needs a model, e.g. claude-code:claude-opus-5-5")
    try:
        options = parse_options(optstr, candidate)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    unknown = set(options) - {"context"}
    if unknown:
        raise SystemExit(f"{candidate}: unknown option(s) {', '.join(sorted(unknown))}; allowed: context")
    return model.strip(), options.get("context") or "none"


def is_arm(candidate: str) -> bool:
    """A claude-code candidate that names its context, so it runs as one arm of an experiment. #995."""
    return kind_of(candidate) == CLAUDE_CODE_PREFIX and "context" in parse_options(
        candidate.partition(":")[2].partition(",")[2], candidate)


def default_repeat(candidates: str) -> int:
    """--repeat when none was given: ARM_REPEAT for a run holding a claude-code arm, else 1. #995."""
    return ARM_REPEAT if any(is_arm(c) for c in split_candidates(candidates)) else 1


def _arm(cls, candidate: str):
    model, ctx = claude_code_parts(candidate)
    try:
        return cls(model, context=ctx)
    except ValueError as exc:
        raise SystemExit(f"{candidate}: {exc}") from None


def context_receipts(planned: list) -> dict:
    """receipt key -> the context an arm ran with and its digest, for each claude-code arm. #995."""
    out = {}
    for _, runner, _ in planned:
        ctx = getattr(runner, "context", None)
        if ctx is not None and ctx.kind != "none":
            out[runner.candidate] = ctx.as_receipt()
    return out


def _repo_repair_runner(candidate: str, gateway: str, max_tokens: int):
    """The agent lane's tool loop over a repo attempt for a text candidate through the gateway. #890."""
    if kind_of(candidate) not in TEXT_KINDS:
        raise SystemExit(f"{candidate}: the repair harness drives a text candidate's tool calls through the "
                         f"gateway; for Opus name its gateway alias (cloud-opus), not claude-code:")
    from evals.runners.agent import served_counter
    from evals.runners.repo_repair import RepoRepairRunner
    from harness import context, serving
    try:
        where = serving.route(candidate, gateway)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if getattr(where, "template", None):
        raise SystemExit(f"{candidate}: the repair harness sends no chat-template kwargs, so "
                         f"{', '.join(where.template)} would be recorded and not run (#921)")
    return RepoRepairRunner(where.base, candidate.partition(",")[0].strip(), model=where.model,
                            sampling=where.sampling or None, served_ctx=context.served_ctx(candidate),
                            max_tokens=max_tokens, count=served_counter(where.base, where.model))


def harness_of(args) -> str:
    """The repo lane's harness a run names; any other lane refuses one. #890."""
    got = getattr(args, "harness", "patch") or "patch"
    if got != "patch" and getattr(args, "modality", "") not in REPO_MODALITIES:
        raise SystemExit("--harness repair is the repo lane's; pass --modality repo")
    return got


def fix_sized(chosen: list[Case], args) -> list[Case]:
    """The chosen cases whose reference fix changes between --min-fix-lines and --max-fix-lines non-test lines. #890, #1176."""
    from evals import repo_size
    limit = getattr(args, "max_fix_lines", None)
    limit = repo_size.MAX_FIX_LINES if limit is None else int(limit)
    floor = getattr(args, "min_fix_lines", None)
    floor = repo_size.MIN_FIX_LINES if floor is None else int(floor)
    if not limit and not floor:
        return chosen
    if args.modality not in REPO_MODALITIES:
        raise SystemExit(f"--{'max' if limit else 'min'}-fix-lines selects repo cases; pass --modality repo")
    if limit and floor > limit:
        raise SystemExit(f"--min-fix-lines {floor} is above --max-fix-lines {limit}; no case can be both")
    from harness import cuts
    got = chosen
    if limit:
        kept = _sized_by(repo_size.at_most, got, limit, "max", "or fewer")
        if len(kept) < len(got):
            cuts.cut("repo_max_fix_lines", "repo cases with a larger reference fix left out of the run", value=limit,
                     kept=len(kept), dropped=len(got) - len(kept))
        got = kept
    if floor:
        kept = _sized_by(repo_size.at_least, got, floor, "min", "or more")
        if len(kept) < len(got):
            cuts.cut("repo_min_fix_lines", "repo cases with a smaller reference fix left out of the run", value=floor,
                     kept=len(kept), dropped=len(got) - len(kept))
        got = kept
    return got


def _sized_by(pick, cases, n: int, flag: str, empty: str) -> list:
    from evals.repo import RepoEnvError
    try:
        kept = pick(cases, n)
    except RepoEnvError as exc:
        raise SystemExit(f"--{flag}-fix-lines: {exc}") from None
    if not kept:
        raise SystemExit(f"no repo case has a reference fix of {n} lines {empty}")
    return kept


def size_report(cases, results) -> str:
    """The run's passes per candidate by reference-fix size quartile; "" when sizes cannot be read. #890."""
    from evals import repo_size
    from evals.repo import RepoEnvError
    from harness import holdout
    try:
        by = repo_size.sizes([c for c in cases if c.modality in REPO_MODALITIES])
    except (RepoEnvError, KeyError):
        return ""
    rows = [{"case_id": holdout.base_id(r.case_id), "candidate": r.candidate, "passed": r.passed} for r in results]
    by = {holdout.base_id(k): v for k, v in by.items()}
    return repo_size.text(repo_size.quartiles(rows, by))


def _repo_runner(candidate: str, gateway: str, max_tokens: int):
    """One completion asked for a diff against a restored commit, for a text or claude-code candidate. #887, #905."""
    kind = kind_of(candidate)
    if kind == CLAUDE_CODE_PREFIX:
        from evals.runners.repo import ClaudeRepoRunner
        return _arm(ClaudeRepoRunner, candidate)
    if kind not in TEXT_KINDS:
        raise SystemExit(f"{candidate} cannot answer with a diff; the repo lane takes a text "
                         f"candidate or claude-code:<model>")
    from evals.runners.repo import RepoRunner
    from harness import serving
    try:
        where = serving.route(candidate, gateway)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    return RepoRunner(where.base, candidate.partition(",")[0].strip(),
                      sampling=where.sampling or None, model=where.model, max_tokens=max_tokens,
                      template=getattr(where, "template", None))


def _build_runner(candidate: str, gateway: str, outdir: Path | None,
                  adherence: str | None = None, max_tokens: int = 0):
    kind = kind_of(candidate)
    if kind in TEXT_KINDS:
        # A gateway alias may carry sampling overrides, so a sweep is a command
        # rather than an edit to a constant. `temperature` is the one that had
        # never been varied: completion.SAMPLING pins svg and web at 0.4 and
        # everything else falls through to DEFAULT_TEMPERATURE. Issue #90.
        from harness import serving
        try:
            where = serving.route(candidate, gateway)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        return CompletionRunner(where.base, candidate.partition(",")[0].strip(),
                                sampling=where.sampling or None, model=where.model,
                                max_tokens=max_tokens, template=getattr(where, "template", None))
    if kind == NEEDLE_KIND:
        from evals.runners.needle import NeedleDecideRunner
        if outdir is None:
            raise SystemExit(f"{candidate} writes decide artifacts; pass --out")
        try:
            return NeedleDecideRunner(candidate, outdir)
        except ValueError as exc:
            raise SystemExit(f"{candidate}: {exc}") from None
    if kind == "tts":
        return _speech_runner(candidate, outdir)
    if kind == "stt":
        return _transcription_runner(candidate)
    if kind == CLAUDE_CODE_PREFIX:
        from evals.runners.claude_code import ClaudeCodeRunner
        return _arm(ClaudeCodeRunner, candidate)
    if kind == REPAIR_PREFIX:
        _, _, rest = candidate.partition(":")
        model, _, optstr = rest.partition(",")
        try:
            options = parse_options(optstr, candidate)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        unknown = set(options) - REPAIR_OPTIONS
        if unknown:
            raise SystemExit(
                f"unknown repair option(s) {', '.join(sorted(unknown))}; "
                f"allowed: {', '.join(sorted(REPAIR_OPTIONS))}")
        if not model.strip():
            raise SystemExit("a repair candidate needs a model, e.g. "
                             "repair:mlx-community/Qwen2.5-7B-Instruct-4bit")
        return RepairRunner(gateway, model.strip(),
                            attempts=int(options.get("attempts", 3)))
    if kind == "chain":
        stage, _, spec = candidate.partition(":")
        if not spec.strip():
            raise SystemExit(f"{candidate} needs a base engine, e.g. "
                             f"{stage}:mflux:flux2-klein-4b")
        try:
            engine = resolve(spec.strip())
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        if outdir is None:
            raise SystemExit(f"{candidate} writes images; pass --out")
        return ChainRunner(engine, stage, outdir)
    if kind == OMNISVG_PREFIX:
        _, _, rest = candidate.partition(":")
        size, _, optstr = rest.partition(",")
        try:
            options = parse_options(optstr, candidate)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        unknown = set(options) - OMNISVG_OPTIONS
        if unknown:
            raise SystemExit(
                f"unknown omnisvg option(s) {', '.join(sorted(unknown))}; "
                f"allowed: {', '.join(sorted(OMNISVG_OPTIONS))}")
        try:
            return OmniSVGRunner(
                size.strip() or "4B",
                candidates=int(options.get("candidates", DEFAULT_CANDIDATES)))
        except ValueError as exc:
            raise SystemExit(f"{candidate}: {exc}") from exc
    if kind in methods.REGISTRY:
        def base(spec):
            runner = _build_runner(spec, gateway, outdir, adherence, max_tokens)
            runner.spec = spec
            return runner
        return methods.build(candidate, base, outdir)
    try:
        engine = resolve(candidate)
    except ValueError as exc:
        # Before anything runs: a typo must not cost a forty-minute generation.
        raise SystemExit(str(exc)) from exc
    if outdir is None:
        raise SystemExit(
            f"{candidate} writes files; pass --out to say where they go")
    return ProcessRunner(engine, outdir, adherence=adherence)


def receipt_key(candidate: str) -> str:
    """The summary key a run of `candidate` writes, or "" if it cannot run. #407."""
    import tempfile
    try:
        with tempfile.TemporaryDirectory() as scratch:
            return build_runner(candidate, "", Path(scratch)).candidate
    except (SystemExit, Exception):  # noqa: BLE001
        return ""


def method_of(candidate: str) -> str:
    """Which METHOD this candidate is, for cases that declare what they can
    fairly test.

    Not a taxonomy of models. The only distinction any case has needed is
    whether a method can put a <text> element in the document at all, and two
    of the three here cannot: `trace` turns glyphs into outlines, and OmniSVG's
    tokenizer emits move/line/curve/arc/close and nothing else. Calling
    everything that is not `trace` an LLM handed chart-bars to OmniSVG, which
    then failed it for missing <text> -- measuring the method, which is the
    exact thing Case.methods exists to prevent.
    """
    kind = kind_of(candidate)
    if kind in methods.REGISTRY:
        return methods.REGISTRY[kind].takes or method_of(methods.base_of(candidate))
    if kind == OMNISVG_PREFIX:
        return OMNISVG_PREFIX
    return "llm"


def unrunnable(candidate: str, modality: str | None) -> str:
    """Why a candidate was skipped, naming the typed spelling a bare repo needed. #645."""
    why = "no cases of a modality it can run, skipped"
    if modality in ("tts", "stt") and kind_of(candidate) != modality:
        why += f"; a {modality} candidate is spelled {modality}:{candidate}"
    return why


def cases_for(candidate: str, cases: list[Case]) -> list[Case]:
    """The cases this candidate can actually run."""
    modality = modality_of(candidate)
    if kind_of(candidate) == NEEDLE_KIND:
        return [c for c in cases if c.modality in NEEDLE_LANES]
    if modality is None:
        text = [c for c in cases if c.modality in TEXT_MODALITIES | AGENT_MODALITIES | REPO_MODALITIES | CRAFT_MODALITIES]
        return _fair(candidate, text) if kind_of(candidate) in methods.REGISTRY else text
    picked = [c for c in cases if c.modality == modality]
    return _fair(candidate, picked)


def _fair(candidate: str, picked: list[Case]) -> list[Case]:
    """The cases whose declared methods take this candidate, in its method's own lanes."""
    method = methods.REGISTRY.get(kind_of(candidate))
    if method is not None and method.lanes:
        picked = [c for c in picked if c.modality in method.lanes]
    # A case may declare which methods it can fairly test. See Case.methods.
    picked = [c for c in picked
              if not c.methods or method_of(candidate) in c.methods]
    language = language_of(candidate)
    if language is not None:
        picked = [c for c in picked if c.language == language]
    return picked


# Modalities whose output varies run to run. Diffusion varies enormously with
# the seed and a language model at temperature 0.2 is not deterministic either;
# Kokoro at a fixed voice and speed produces the same bytes every time, so
# repeating it burns time averaging three identical numbers. `extract` is
# excluded for a different reason: the answer is one token and the whole point
# of the lane is that it is cheap, so three samples of "137" buys nothing.
#
# `music` is here on MEASUREMENT rather than on principle: four runs of the
# same case at a pinned seed scored wer 0.1515, 0.0000, 0.3333 and 0.1053,
# because ACE-Step's 5Hz chain-of-thought samples at its own temperature and
# `seed` only reaches the diffusion below it (RULE #280). Omitting it made
# --repeat a silent no-op for the one lane that needs it most.
STOCHASTIC_MODALITIES = {"image", "video", "svg", "web", "code", "music", "agent", "repo"}


#: Screen settings: the smallest thing that still proves the pipeline ran. Steps are the model's own, never shrunk. #691.
SCREEN_PARAMS = {"width": 256, "height": 256, "seconds": None, "frames": None}
#: The most cases a screen draws per (modality, language); screen_counts says how many it needs. #691.
SCREEN_CASES = 6


def screen_cap(modality: str) -> int:
    """The most cases a screen of this lane races: the code anchor subset when it passed its validation, else SCREEN_CASES. #2288."""
    return len(code_anchor.active()) or SCREEN_CASES if modality == code_anchor.LANE else SCREEN_CASES


def screen_pool(cases: list[Case]) -> list[Case]:
    """The dev cases, plus any (modality, language) only holdout covers. #479."""
    from harness import holdout
    dev = holdout.only(cases, "dev")
    have = {(c.modality, c.language) for c in dev}
    return dev + [c for c in cases if c not in dev
                  and ((c.modality, c.language) not in have or code_anchor.anchored(c))]


def screen_rates(cases: list[Case]) -> dict[tuple[str, str], tuple[float, bool]]:
    """(modality, language) -> (the incumbent's stored pass rate on its cases, whether any row measured it). #691."""
    from harness import screen
    ids: dict[tuple[str, str], list[str]] = {}
    for c in cases:
        ids.setdefault((c.modality, c.language), []).append(c.id)
    return {g: screen.incumbent_measure(g[0], got) for g, got in ids.items()}


def screen_counts(cases: list[Case], rates: dict | None = None) -> dict[tuple[str, str], int]:
    """(modality, language) -> cases a model as good as the incumbent fails all of with chance under 1 - SCREEN_CONFIDENCE. #691."""
    from harness import screen
    rates = screen_rates(cases) if rates is None else rates
    return {g: screen.cases_needed(rate, 1 - screen.SCREEN_CONFIDENCE) for g, (rate, _) in rates.items()}


def screen_caveat(rates: dict) -> str:
    """What a screen's count rests on that no row measured, for its verdict to say; "" when every rate was measured. #691."""
    from harness import power
    lanes = sorted({g[0] for g, (_, measured) in rates.items() if not measured})
    if not lanes:
        return ""
    return (f"the {', '.join(lanes)} incumbent's pass rate was unmeasured, so the case count "
            f"assumed {power.UNSEEN:g}")


def _shrunk(c: Case) -> Case:
    """The case at screen settings: only its size is cut, never its steps. #691."""
    params = dict(c.params)
    for k, v in SCREEN_PARAMS.items():
        if k in params and v is not None:
            params[k] = min(params[k], v) if isinstance(params[k], int) else v
    return dataclasses.replace(c, params=params)


def race_plan(args, pool: list[Case]):
    """The screen race of this lane over the dev cases the incumbent has stored cells on and the screen does not shrink, or None. #2166."""
    from harness import screen_race
    if not args.screen:
        return None
    anchored = code_anchor.active() if args.modality == code_anchor.LANE else []
    ids = [c.id for c in pool if _shrunk(c).params == c.params and (not anchored or code_anchor.anchored(c))]
    got = screen_race.plan(args.modality, ids, len(anchored) or SCREEN_CASES)
    return dataclasses.replace(got, cap=min(got.cap, len(got.order))) if got and anchored else got


def _raced_each(cases: list[Case], plan) -> list[Case]:
    """The race's cases in weed-out order, up to its cap: those of its lane the incumbent has a stored cell on. #2166."""
    from harness import holdout
    at = {c: i for i, c in enumerate(plan.order)}
    mine = [c for c in cases if c.modality == plan.lane and holdout.base_id(c.id) in at and _shrunk(c).params == c.params]
    return sorted(mine, key=lambda c: at[holdout.base_id(c.id)])[:plan.cap]


def _screen_each(cases: list[Case], counts: dict | None = None, plan=None) -> list[Case]:
    """screen_counts cases (at most SCREEN_CASES) for each (modality, language), dealt across case id families; a race's, in its order. #691, #2166."""
    raced = _raced_each(cases, plan) if plan is not None else []
    if raced:
        return raced
    cases = [c for c in cases if not code_anchor.anchored(c)]
    groups: dict[tuple[str, str], dict[str, list[Case]]] = {}
    for c in sorted(cases, key=lambda c: c.id):
        groups.setdefault((c.modality, c.language), {}).setdefault(c.id.split("-")[0], []).append(c)
    out = []
    for g, families in groups.items():
        k = min((counts or {}).get(g, SCREEN_CASES), SCREEN_CASES)
        queues = list(families.values())
        picked = []
        while len(picked) < k and any(queues):
            picked += [q.pop(0) for q in queues if q][:k - len(picked)]
        out += picked
    return out


def screen_until(pool: list[Case], picked: list[Case], counts: dict, chosen: list[Case]) -> str:
    """The harness choice a zero-pass screen of `picked` waits on: size, case cap, the lane's cases, or confidence. #691."""
    from harness import screen
    native = {c.id: c.params for c in pool}
    if any(native.get(c.id, {}).get(k) != c.params.get(k) for c in picked for k in ("width", "height")):
        return f"limit:{knobs.limit('screen_size', SCREEN_PARAMS['width'], 'pixels')}"
    groups = {(c.modality, c.language) for c in picked}
    have = {g: sum(1 for c in pool if (c.modality, c.language) == g) for g in groups}
    need = {g: counts.get(g, SCREEN_CASES) for g in groups}
    if any(need[g] > SCREEN_CASES and have[g] > SCREEN_CASES for g in groups):
        return f"limit:{knobs.limit('screen_cases', SCREEN_CASES, 'cases')}"
    short = sorted(g for g in groups if have[g] < need[g])
    if short:
        lane = short[0][0]
        return f"cases:{lane}>{sum(1 for c in chosen if c.modality == lane)}"
    return f"limit:{knobs.limit('screen_confidence', screen.SCREEN_CONFIDENCE, 'share')}"


def screen_cases(cases: list[Case], candidates=(), counts: dict | None = None, plan=None) -> list[Case]:
    """SCREEN_CASES cases per modality AND LANGUAGE, shrunk in size only. Cheap enough to be wrong about.

    Keyed on modality alone this took the alphabetically first id, so the tts
    lane always picked `fr-liaison` and cases_for -- which filters by the
    candidate's language -- then matched nothing for every English candidate.
    The tier returned "no cases of a modality it can run" for the lane's own
    adopted default. Issue #194.

    Per candidate the cost is unchanged: cases_for still narrows to the one
    case in that candidate's language.

    Given `candidates`, each one's pick comes from the cases its method can
    take, so omnisvg is not handed chart-bars and left with nothing. #555.
    """
    counts = screen_counts(cases) if counts is None else counts
    groups = [cases_for(c, cases) for c in candidates] or [cases]
    picked: dict[str, Case] = {}
    for group in groups:
        for c in _screen_each(group, counts, plan):
            picked.setdefault(c.id, c)
    out = [_shrunk(c) for c in picked.values()]
    return out


def expand_cases(cases: list[Case], repeat: int) -> list[Case]:
    """Turn each stochastic case into `repeat` cases with different seeds.

    One sample per prompt ranks noise. A single generation decides a comparison
    on luck, and the whole point of the suite is that the comparison means
    something.
    """
    if repeat < 1:
        raise SystemExit(f"--repeat must be at least 1, got {repeat}")
    if repeat == 1:
        return cases

    out: list[Case] = []
    for case in cases:
        if case.modality not in STOCHASTIC_MODALITIES:
            out.append(case)
            continue
        base = case.params.get("seed", 0)
        for i in range(repeat):
            out.append(replace(case, id=f"{case.id}#{i + 1}",
                               # A copy, never the same dict: Case is frozen but
                               # its params are not, and mutating them would
                               # rewrite the case the caller still holds.
                               params={**case.params, "seed": base + i}))
    return out


def unrun_summary(cases: list[Case], candidates: list[str]) -> str:
    """Which cases no candidate in this run can execute.

    A case that silently never runs is invisible, and the summary below it
    looks complete. That is the same class of problem as a silent pass: an
    entire lane goes unmeasured and nothing says so.
    """
    covered = {c.id for candidate in candidates
               for c in cases_for(candidate, cases)}
    missed = [c for c in cases if c.id not in covered]
    if not missed:
        return ""
    by_modality: dict[str, list[str]] = {}
    for case in missed:
        by_modality.setdefault(case.modality, []).append(case.id)
    return "; ".join(f"{modality}: {', '.join(ids)}"
                     for modality, ids in sorted(by_modality.items()))


def select_cases(cases: list[Case], modality: str) -> list[Case]:
    if modality != "all" and modality not in MODALITIES:
        raise SystemExit(f"unknown modality '{modality}'; known: "
                         f"{', '.join(ALL_MODALITIES)}")
    # The agent, repo and craft lanes take minutes per case or an installed app, so `all` leaves them out. #474, #887, #1209.
    chosen = ([c for c in cases if c.modality not in AGENT_MODALITIES | REPO_MODALITIES | CRAFT_MODALITIES]
              if modality == "all" else [c for c in cases if c.modality == modality])
    if not chosen:
        raise SystemExit(f"no cases for modality '{modality}'")
    return chosen


def load_selected(args) -> list[Case]:
    """The run's cases: --cases plus, when --cases is the shipped tree, the local-only ones. #654."""
    shipped = Path(args.cases).resolve() == core.SHIPPED.resolve()
    local = Path(args.local_cases) if getattr(args, "local_cases", None) else core.local_root()
    loaded = core.load_suite(args.cases, local, args.modality) if shipped else core.load_cases(args.cases)
    from harness import holdout
    if getattr(args, "split", "all") not in (holdout.REAL, holdout.ALL_REAL):
        loaded = [c for c in loaded if not holdout.separate(c)]
    return select_cases(loaded, args.modality)


def sized(chosen: list[Case], args) -> list[Case]:
    """The chosen cases cut to --size's stratum of history tasks. #997."""
    size = getattr(args, "size", "all") or "all"
    if size == "all":
        return chosen
    from evals.importers import history
    got = history.only_size(chosen, size)
    if not got:
        raise SystemExit(f"no {args.modality} cases of size {size}")
    return got


def screen_subset(chosen: list[Case], args) -> list[Case]:
    """The chosen cases cut to the repo screening subset when --repo-screen asks for it. #1176."""
    if not getattr(args, "repo_screen", False):
        return chosen
    if args.modality != "repo":
        raise SystemExit("--repo-screen draws from the repo lane; pass --modality repo")
    from evals import repo_screen
    try:
        return repo_screen.pick(chosen)
    except repo_screen.Refused as exc:
        raise SystemExit(f"--repo-screen: {exc}")


def parse_args(argv: list[str] | None = None):
    return _parser().parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    from harness import purpose
    purpose.set_process(purpose.EVAL)
    args = parse_args(argv)
    return _main(args)


def _parser():
    ap = argparse.ArgumentParser(prog="evals.run")
    ap.add_argument("--compare", nargs="+", metavar="RESULTS.JSON",
                    help="put finished runs in one table, or refuse if their "
                         "receipts say they are not comparable")
    ap.add_argument("--across", default="",
                    help="with --compare, the ONE receipt axis these runs vary "
                         "on. Reports what changed cell by cell instead of "
                         "ranking them, and still refuses if a second axis "
                         "also differs")
    ap.add_argument("--modality", required=False,
                    help=f"one of {', '.join(ALL_MODALITIES)}, or 'all'")
    ap.add_argument("--candidates", required=False,
                    help="comma-separated gateway aliases and/or engine specs")
    ap.add_argument("--from-winners", action="store_true",
                    help="take the candidate from what the stored runs say "
                         "won this lane, rather than from a constant. A "
                         "deployment built around 'the current winner' must "
                         "read it rather than be told it")
    ap.add_argument("--gateway", default=completion.gateway_url())
    ap.add_argument("--cases", default=str(ROOT / "cases"))
    ap.add_argument("--local-cases", default=None,
                    help="local-only cases added to the shipped ones "
                         "(default: $LOCALHARNESS_HOME/cases)")
    ap.add_argument("--out", default=None,
                    help="write artifacts and results.json here "
                         "(default: a new directory under "
                         "$LOCALHARNESS_HOME/runs)")
    ap.add_argument("--adherence", choices=("pickscore", "hpsv2"), default=None,
                    help="score how well each image matches its prompt. Loads a "
                         "multi-GB preference model, so it is opt-in and needs "
                         "`uv sync --group metrics`. Scores from the two "
                         "backends are NOT comparable to each other")
    ap.add_argument("--screen", action="store_true",
                   help="cheapest tier: one case per candidate at minimal "
                        "settings, answering only whether it runs. Never a "
                        "ranking")
    ap.add_argument("--repeat", type=int, default=None,
                    help="samples per case, each with a different seed. One "
                         "sample per prompt ranks noise; 3 is the usual "
                         "minimum for an image comparison you would act on. "
                         f"Default 1, or {ARM_REPEAT} when a candidate is a claude-code arm (context=)")
    ap.add_argument("--split", choices=("all", "dev", "holdout", "real", "all+real"), default="all",
                    help="which side of the per-lane holdout split to run; the "
                         "screen always runs dev (#479); real is the code lane's real-work "
                         "cases, a split of their own, left out of all; all+real is both (#2289)")
    ap.add_argument("--size", choices=("all", "small", "large"), default="all",
                    help="repo lane: only history tasks of this size stratum; small is the #888 "
                         "pilot cap the local models were sized for (#997)")
    ap.add_argument("--repo-screen", action="store_true",
                    help="repo lane: only the screening subset, repo_screen_cases cases stratified by group "
                         "and variant (evals/repo_screen.py, #1176)")
    ap.add_argument("--unscreened", action="store_true",
                    help="repo lane: run more cases than the screen for a candidate whose repo screen has not "
                         "survived, or has not run (#1353)")
    ap.add_argument("--harness", choices=("patch", "repair"), default="patch",
                    help="repo lane: patch asks for one diff; repair runs a bounded tool loop (list, search, "
                         "read, apply_patch, visible run_tests, finish) graded the same way (#890)")
    ap.add_argument("--max-fix-lines", type=int, default=None, metavar="N",
                    help="repo lane: only cases whose reference fix changes at most N non-test lines "
                         "(knob repo_max_fix_lines, default 0 = all) (#890)")
    ap.add_argument("--min-fix-lines", type=int, default=None, metavar="N",
                    help="repo lane: only cases whose reference fix changes at least N non-test lines, so one "
                         "size quartile runs alone (knob repo_min_fix_lines, default 0 = all) (#1176)")
    ap.add_argument("--knob", action="append", default=[], metavar="NAME=VALUE",
                    help="run at this setting of a registered exam knob, recorded on the "
                         "receipt; repeatable (harness/knobs/, #636)")
    ap.add_argument("--max-tokens", type=int, default=None,
                    help="reply budget for every text request, recorded on the "
                         "receipt (default: the lane's, completion.BUDGET) (#628)")
    ap.add_argument("--budget-ladder", nargs="?", const="default", default=None,
                    metavar="N,N,...",
                    help="retry a reply cut off at its budget at the next larger one, e.g. "
                         "4000,16000,32000,65536; bare, the lane's (completion.LADDER). Capped by "
                         "each candidate's served context, recorded on the receipt (#668)")
    ap.add_argument("--pinned-arms", action="store_true",
                    help="a paired run: an arm whose GGUF this machine's interactive server pins is answered "
                         "there, not loaded again on the router; its rows are flagged co-tenant (#1578)")
    ap.add_argument("--resume", action="store_true",
                    help="continue the run checkpointed in --out, skipping finished cases; "
                         f"exits {watch.STALE} if it was another exam (#813)")
    ap.add_argument("--stop-at", type=float, default=None, metavar="EPOCH",
                    help=f"pause between cases at this time, rows checkpointed, exit {watch.PAUSED}; "
                         f"a `{watch.PAUSE_FILE}` file in --out or SIGUSR1 pauses it too (#813)")
    ap.add_argument("--stop-after", type=float, default=None, metavar="SECONDS",
                    help="pause this many seconds after the run holds the machine, or at --stop-at if sooner; "
                         "a slice spends none of its time waiting for the lock (#1554)")
    ap.add_argument("--stop-cells", type=int, default=None, metavar="CELLS",
                    help="pause after this many more cells (a case every candidate ran), rounded up to a paired "
                         f"block, rows checkpointed, exit {watch.PAUSED}, for an interim look (#2167)")
    ap.add_argument("--plan-s", type=float, action="append", default=None, metavar="SECONDS",
                    help="planned seconds per case, once per candidate in order, written to "
                         f"{watch.PROGRESS} for a watchdog (#810). Default: each candidate's "
                         "stored mean on this machine, else --budget-min over the cases")
    ap.add_argument("--budget-min", type=float, default=None,
                    help="a stated budget for the whole run, the plan where no receipt gives one (#810)")
    ap.add_argument("--order", default=None, metavar="ORDER.JSON",
                    help="a JSON list of case ids to run first, in that order, each repeat a pass over them; "
                         "a paired measure writes it from the incumbent's draws (harness/weedout.py, #1439)")
    ap.add_argument("--only", default=None, metavar="CASES.JSON",
                    help="a JSON list of case ids: run just those of the split; an incumbent fill of a closed lane's unmeasured holdout cases (#2229)")
    ap.add_argument("--reuse", default=None, metavar="REUSE.JSON",
                    help="incumbent cells a paired measure takes from stored draws under the same "
                         "content identity; not run here, refused if the identity changed (#1094)")
    return ap


def _main(args) -> int:
    # SAME GUARD AS `lh`, and this is the entry point that actually downloads:
    # `lh discover --screen` prints this very command for a user to copy, so
    # without it the screen tier hands out the unguarded path. Issue #191.
    env.guard()
    if args.compare:
        return compare_runs(args.compare, getattr(args, "across", ""))
    # Required for a RUN, not for a comparison. Left off `required=True` so
    # `--compare` can stand alone; enforced here so a normal run still fails
    # loudly rather than halfway through.
    missing = [f"--{n}" for n in ("modality", "candidates")
               if not getattr(args, n)]
    if missing:
        raise SystemExit(f"{' and '.join(missing)} required (or use --compare)")
    from harness import exclusive
    # One model-loading run on the machine at a time, across projects (#314); a cloud-only run takes a cloud slot (#1135).
    with contextlib.ExitStack() as stack:
        try:
            kind = lock_kind(args)
            stack.enter_context(exclusive.held(kind, announce=lambda m: print(
                f"evals.run: {m}", file=sys.stderr, flush=True), deadline_s=deadline_s(args),
                node=node_of(args) if kind in exclusive.NODE else ""))
        except exclusive.StoreDown as exc:
            raise SystemExit(f"evals.run: {exc}") from exc
        from harness import job_procs
        item = job_procs.item_s() if args.stop_at is None and args.stop_after is None else None
        if item is not None:
            # The worker runs this job in items: stop at the item's end and say so, so it queues the next. #1618.
            args.stop_after, args.queue_item = item, True
        args.ceiling_at = args.stop_at
        if getattr(args, "stop_after", None) is not None:
            after = watch.clock() + args.stop_after
            args.stop_at = after if args.stop_at is None else min(args.stop_at, after)
        return _execute(args)


def hosted(candidate: str, config=None) -> bool:
    """Whether no server on this machine answers `candidate`: claude-code, or a hosted gateway entry. #1135."""
    kind = kind_of(candidate)
    if kind == CLAUDE_CODE_PREFIX:
        return True
    if kind == REPAIR_PREFIX:
        return hosted(candidate.partition(":")[2].partition(",")[0].strip(), config)
    return kind == "gateway" and models.hosted(candidate, config)


def lock_kind(args, config=None) -> str:
    """The lock a run takes: a cloud slot when every candidate is hosted, a node's when one node serves them all, else the GPU lock. #1135, #778."""
    if getattr(args, "adherence", None) or getattr(args, "from_winners", False):
        return "eval"
    candidates = split_candidates(getattr(args, "candidates", "") or "")
    if candidates and all(hosted(c, config) for c in candidates):
        return "cloud-eval"
    return "node-eval" if node_of(args, config) else "eval"


def node_of(args, config=None) -> str:
    """The node that serves every candidate first, so the run loads nothing here; "" for any other run. #778, #1689."""
    from harness import node_state
    candidates = split_candidates(getattr(args, "candidates", "") or "")
    if not candidates or any(kind_of(c) != "gateway" for c in candidates):
        return ""
    return node_state.placed(candidates, config)[0]


def queued_args(argv):
    """The parsed arguments of a queued `-m evals.run ...` command; None for any other command or a bad one."""
    argv = [str(a) for a in argv]
    at = next((i + 2 for i in range(len(argv) - 1) if argv[i] == "-m" and argv[i + 1] == "evals.run"), None)
    if at is None:
        at = next((i + 1 for i, a in enumerate(argv) if a.replace("\\", "/").endswith("evals/run.py")), None)
    if at is None:
        return None
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            return parse_args(argv[at:])
    except SystemExit:
        return None


def argv_lock_kind(argv, config=None) -> str | None:
    """The lock_kind a queued `-m evals.run ...` command will take; None for any other command. #1153."""
    args = queued_args(argv)
    return None if args is None or args.compare else lock_kind(args, config)


def argv_node(argv, config=None) -> str:
    """The node a queued `-m evals.run ...` command's candidates are all served by; "" for any other. #1689."""
    args = queued_args(argv)
    return "" if args is None or args.compare else node_of(args, config)


def deadline_s(args) -> float | None:
    """The longest this run may hold the machine: a screen's per-candidate deadlines summed, else None. #705."""
    if not args.screen:
        return None
    from harness import screen
    each = [screen.deadline_s(c.strip()) for c in args.candidates.split(",") if c.strip()]
    return sum(each) if each and all(each) else None


def knob_overrides(pairs) -> dict:
    """{knob: value} from NAME=VALUE pairs; a name that is not an exam knob is refused. #636."""
    out = {}
    for pair in pairs or ():
        name, sep, value = str(pair).partition("=")
        if not sep:
            raise SystemExit(f"--knob takes NAME=VALUE, not {pair!r}")
        try:
            out[name.strip()] = float(value)
        except ValueError:
            raise SystemExit(f"--knob {name}: {value!r} is not a number") from None
    try:
        knobs.settings("", out)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    return out


def _execute(args) -> int:
    overrides = knob_overrides(getattr(args, "knob", None))
    with knobs.rebind(overrides), pinned_arms(args), contextlib.ExitStack() as held:
        return _execute_at(args, overrides, held)


@contextlib.contextmanager
def pinned_arms(args):
    """With --pinned-arms, each arm this machine's interactive server pins is answered there for the run. #1578."""
    if not getattr(args, "pinned_arms", False):
        yield {}
        return
    if args.screen:
        raise SystemExit("--pinned-arms is a paired run's; a screen measures a candidate on the eval router")
    from harness import interactive
    with interactive.answer(split_candidates(args.candidates or "")) as got:
        for stem, base in got.items():
            print(f"── {stem}: answered by the interactive server's pinned copy at {base}, beside its "
                  f"pinned lanes; its rows are flagged co-tenant (#1578)", flush=True)
        if not got:
            print("── --pinned-arms: no arm is pinned on this machine's interactive server now; "
                  "every arm goes to its own server", file=sys.stderr, flush=True)
        yield got


def co_tenants(specs: dict) -> dict:
    """receipt key -> the interactive server an arm was answered by and what it shared it with. #1578."""
    from harness import interactive, serving
    out = {}
    for key, spec in specs.items():
        stem = serving.router_stem(text_spec(spec)) if text_candidate(spec) else ""
        base = interactive.answering(stem) if stem else ""
        if base:
            out[key] = interactive.co_tenancy(base, stem)
    return out


def flag_co_tenants(results, shared: dict) -> None:
    """Mark each row an interactive-server arm answered, so its timing is never read as uncontended. #1578, #1558."""
    for r in results:
        got = shared.get(r.candidate)
        if not got or r.metrics.get("co_tenant"):
            continue
        r.metrics["co_tenant"] = 1
        lanes = ", ".join(f"{lane} {stem}" for lane, stem in got["pinned"].items())
        r.warnings.append(f"answered by the interactive server at {got['server']} beside its pinned lanes "
                          f"({lanes}): its timing is contended (#1578)")


def _plan(args) -> tuple[str, list, list]:
    """(split side, chosen cases, the cases the run expands them to), before a screen narrows them."""
    if args.repeat is None:
        args.repeat = default_repeat(args.candidates or "")
    if args.screen:
        # A screen is allowed to be statistically worthless. Its job is to
        # reject what does not run at all, which is how most things here have
        # failed: seedvr2 crashed 0/3, local-small never closed a tag 0/9.
        args.repeat = 1
        args.adherence = ""
    from harness import holdout
    side = "dev" if args.screen else (getattr(args, "split", "") or "all")
    chosen = fix_sized(screen_subset(sized(load_selected(args), args), args), args)
    pool = screen_pool(chosen) if args.screen else holdout.only(chosen, side)
    pool = only_ids(pool, getattr(args, "only", None))
    ran = rows_per_case(pool, args.repeat)
    if ran != args.repeat:
        print(f"--repeat {args.repeat} ignored: {args.modality} is deterministic, so each case runs once and the "
              f"receipt says repeat {ran} (#1272)", file=sys.stderr)
        args.repeat = ran
    return side, chosen, ordered(expand_cases(pool, args.repeat), getattr(args, "order", None))


def only_ids(cases: list[Case], path) -> list[Case]:
    """The cases whose base id the --only file names; all of them with no file. #2229."""
    if not path:
        return cases
    from harness import holdout
    try:
        ids = {str(c) for c in json.loads(Path(path).read_text(encoding="utf-8"))}
    except (OSError, ValueError) as exc:
        raise SystemExit(f"--only {path}: {exc}") from None
    return [c for c in cases if holdout.base_id(c.id) in ids]


def ordered(cases: list[Case], path) -> list[Case]:
    """Cases by repeat, then by their place in the --order file; cases it does not name keep their order after. #1439."""
    if not path:
        return cases
    from harness import holdout, paired
    try:
        ids = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"--order {path}: {exc}") from None
    at = {str(c): i for i, c in enumerate(ids)}
    return [c for _, c in sorted(enumerate(cases), key=lambda x: (
        paired.repeat_index(x[1].id), at.get(holdout.base_id(x[1].id), len(at)), x[0]))]


def rows_per_case(cases: list[Case], repeat: int) -> int:
    """The rows each case gets at `repeat`: `repeat` when expand_cases repeats any of them, else 1. #1272."""
    return repeat if repeat < 2 or any(c.modality in STOCHASTIC_MODALITIES for c in cases) else 1


def _gateway_name(candidate: str) -> str:
    """The gateway alias a candidate's requests go to: a repair harness's inner model, else itself."""
    if kind_of(candidate) == REPAIR_PREFIX:
        return candidate.partition(":")[2].partition(",")[0].strip()
    return candidate


def spend_check(candidates: list[str], cases: list) -> dict | None:
    """The API spend estimate for the metered candidates, {candidate: {lane: cases}}, and its refusal. #1214."""
    from harness import api_spend
    plan: dict = {}
    for c in candidates:
        if kind_of(_gateway_name(c)) != "gateway":
            continue
        lanes = plan.setdefault(_gateway_name(c), {})
        for case in cases_for(c, cases):
            lanes[case.modality] = lanes.get(case.modality, 0) + 1
    return api_spend.check_run(plan)


def argv_spend_refusal(argv) -> str:
    """Why a queued `-m evals.run ...` command must not be queued for the API budget, or "". #1214."""
    args = queued_args(argv)
    if args is None or args.compare or not args.modality or not args.candidates:
        return ""
    from harness import api_spend
    candidates = split_candidates(args.candidates)
    if not any(kind_of(_gateway_name(c)) == "gateway" and api_spend.metered(api_spend.entry(_gateway_name(c)))
               for c in candidates):
        return ""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            _, _, cases = _plan(args)
    except SystemExit:
        # A bad case selection is the run's own error to report when it starts; the gateway refusal still holds.
        return ""
    got = spend_check(candidates, cases)
    return got["refuse"] if got else ""


def screen_refusal(args, candidates: list[str], cases: list) -> str:
    """Why a repo run larger than the screen waits for a candidate's repo screen, or "". #1353."""
    from evals import repo_screen
    from harness import holdout
    from harness import memory_store as ms
    if (args.modality != repo_screen.LANE or args.screen or getattr(args, "repo_screen", False)
            or getattr(args, "unscreened", False)):
        return ""
    if len({holdout.base_id(c.id) for c in cases}) <= int(repo_screen.CASES):
        return ""
    if getattr(args, "resume", False) and args.out and (Path(args.out) / watch.CHECKPOINT).is_file():
        return ""
    local = [c for c in candidates if not hosted(c)]
    if not local:
        return ""
    conn = ms.connect()
    try:
        return repo_screen.refusal(conn, local, load_selected(args))
    finally:
        conn.close()


def screen_first(args, candidates: list[str], cases: list) -> None:
    why = screen_refusal(args, candidates, cases)
    if why:
        raise SystemExit(f"evals.run: {why}")


def argv_screen_refusal(argv) -> str:
    """Why a queued `-m evals.run ...` repo exam must wait for a screen, or "". #1353."""
    args = queued_args(argv)
    if args is None or args.compare or args.modality != "repo" or not args.candidates:
        return ""
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            _, _, cases = _plan(args)
    except SystemExit:
        return ""
    return screen_refusal(args, split_candidates(args.candidates), cases)


def _execute_at(args, overrides: dict, held: contextlib.ExitStack) -> int:
    from harness import holdout
    side, chosen, cases = _plan(args)
    harness = harness_of(args)
    # An engine spec contains commas, which are also the candidate separator.
    # Split on commas that start a new candidate, i.e. those followed by a
    # known engine prefix or by something with no '=' in it.
    if getattr(args, "from_winners", False):
        if args.candidates:
            raise SystemExit("--from-winners and --candidates say two "
                             "different things about what to run; pass one")
        args.candidates = winner_for(args.modality)
        print(f"── winner for {args.modality}: {args.candidates}", flush=True)
    candidates = split_candidates(args.candidates)
    spend = spend_check(candidates, cases)
    if spend is not None:
        from harness import api_spend
        print(f"── {api_spend.describe(spend)}", flush=True)
        if spend["refuse"]:
            raise SystemExit(f"evals.run: {spend['refuse']}")
    screen_first(args, candidates, cases)
    effective_template(args.modality, candidates)
    ladder = run_ladder(args.modality, getattr(args, "budget_ladder", None))
    if ladder and getattr(args, "max_tokens", None) is not None:
        raise SystemExit("--budget-ladder and --max-tokens say two things about the reply "
                         "budget; pass one")
    budget, caps = ((ladder[-1], {}) if ladder else
                    reply_budget(args.modality, getattr(args, "max_tokens", None), candidates, harness))
    if any(c["from"] != "budget" for c in caps.values()):
        from harness import reply_cap
        print(f"── reply budget {budget}: " + "; ".join(f"{s}: {reply_cap.said(c)}" for s, c in caps.items()),
              flush=True)
    pool, counts, untils, caveat, racing = cases, {}, {}, "", None
    if args.screen:
        candidates = greedy(candidates)
        rates = screen_rates(pool)
        counts, caveat = screen_counts(pool, rates), screen_caveat(rates)
        racing = race_plan(args, pool)
        cases = screen_cases(pool, candidates, counts, racing)
    outdir = resolve_outdir(args.out, args.modality)
    if outdir:
        outdir.mkdir(parents=True, exist_ok=True)
    refused = watch.claim(outdir, held)
    if refused:
        print(f"refused: {refused}; one writer per run directory (#1740)", file=sys.stderr)
        return 1
    running = {holdout.base_id(c.id) for c in cases}
    idents = {c: content_identity(args.modality, c, budget, ladder, overrides,
                                  [x for x in chosen if x.id in running], harness) for c in candidates}
    taken = reused_cells(getattr(args, "reuse", None), idents, cases)
    identity = {"modality": args.modality, "candidates": candidates, "repeat": args.repeat,
                "split": side, "split_version": holdout.version(args.modality), "cases_digest": cases_digest(cases),
                "max_tokens": budget, "budget_ladder": list(ladder),
                "knobs": knobs.settings(args.modality, overrides),
                "identities": {c: combined_identity(idents[c]) for c in candidates},
                "case_identities": {c: {"digest": idents[c].get("digest", ""), "cases": idents[c].get("cases") or {}}
                                    for c in candidates}}
    if harness != "patch":
        identity["harness"] = harness
    if taken:
        identity["reuse"] = {k: v for k, v in taken.items() if k != "runs"}
    had = watch.read(outdir) if outdir else None
    if had and had[1] and not getattr(args, "resume", False):
        print(f"refused: the checkpoint in {outdir} holds {len(had[1])} finished case(s); "
              f"pass --resume to continue it, or name another --out (#1441)", file=sys.stderr)
        return 1
    had = had if getattr(args, "resume", False) else None
    changed = watch.differs(had[0], identity) if had else []
    kept = watch.kept_rows(had[0], identity, had[1]) if changed else None
    if changed and not kept:
        print(f"stale: the checkpoint in {outdir} ran another exam "
              f"({', '.join(changed)} changed); not resumed", file=sys.stderr)
        return watch.STALE
    if kept:
        print(f"── {', '.join(changed)} changed: {len(kept)} of {len(had[1])} checkpointed row(s) kept, "
              f"the rest rerun (#2107)", flush=True)
        had = (identity, kept)
    restored: dict = {}
    for row in (had or ({}, []))[1]:
        restored.setdefault(row.get("candidate"), []).append(row)
    # Progress names this process before the checkpoint exists, so no exit leaves a dir with no state. #1740.
    prior = watch.read_progress(outdir) if had else {}
    watch.Progress(outdir, watch.Watch(outdir=outdir), {}, int(prior.get("total") or 0),
                   len(kept) if kept else int(prior.get("done") or 0)).write()
    ckpt = watch.Checkpoint(outdir, identity, keep=bool(had), rows=kept or None)
    # A pause request was for the run it paused, not this one.
    (outdir / watch.PAUSE_FILE).unlink(missing_ok=True)

    pressed = warn_if_pressed()
    skipped = unrun_summary(cases, candidates)
    if skipped:
        print(f"\nnot run, no candidate for them -- {skipped}", file=sys.stderr)

    results, specs, planned, launches, evicted, pooled = [], {}, [], {}, {}, {}
    completion.SERVED.clear()
    completion.POOL_FULL.clear()
    for candidate in candidates:
        mine = cases_for(candidate, cases)
        if args.screen:
            mine = _screen_each(mine, counts, racing)
        if taken and candidate == taken["spec"]:
            gone = set(taken["cells"])
            mine = [c for c in mine if c.id not in gone]
            print(f"\n── {candidate}: {len(gone)} cell(s) from stored draws under its identity, "
                  f"{len(mine)} to run (#1094)", flush=True)
        elif not mine:
            print(f"\n── {candidate}: {unrunnable(candidate, args.modality)}",
                  file=sys.stderr)
            continue
        runner = build_runner(candidate, args.gateway, outdir,
                              adherence=args.adherence, modality=args.modality,
                              max_tokens=budget, **({"harness": harness} if harness != "patch" else {}))
        knobs.apply(runner, overrides)
        if runner.candidate in specs:
            # One key, one row set and one artifact name: the second would overwrite the first. #429.
            raise SystemExit(f"{specs[runner.candidate]} and {candidate} both "
                             f"run as {runner.candidate}; run them separately")
        specs[runner.candidate] = candidate
        if args.screen:
            untils[runner.candidate] = screen_until(cases_for(candidate, pool), mine, counts, chosen)
        _servable(candidate)
        planned.append((candidate, runner, mine))
        models.warn(candidate)
    resolved = resolved_models(specs)
    clocks = engine_timeouts(args.modality, planned)
    total = sum(len(mine) for _, _, mine in planned)
    eye = watch.Watch(planned=planned_seconds(args, planned, budget, ladder, total, candidates),
                      stop_at=getattr(args, "stop_at", None), ceiling_at=getattr(args, "ceiling_at", None),
                      outdir=outdir)
    todo, races = [], {}
    for candidate, runner, mine in planned:
        prior = restored.get(runner.candidate, [])
        done = {r.get("case_id") for r in prior}
        results.extend(restored_result(r) for r in prior)
        eye.walls[runner.candidate] = [float(r.get("wall_s") or 0.0) for r in prior]
        rest = [c for c in mine if c.id not in done]
        if racing is not None and mine and mine[0].modality == racing.lane:
            races[runner.candidate] = screen_race.Race(racing)
            if any(races[runner.candidate].add(r.get("case_id"), bool(r.get("passed")))
                   for r in prior if (r.get("failure_class") or "") not in reasons.NEVER_RAN):
                rest = []
        eye.left[runner.candidate] = len(rest)
        todo.append((candidate, runner, rest))
    if restored:
        print(f"── resumed: {len(results)} of {total} case(s) already done", flush=True)
    progress = watch.Progress(outdir, eye, specs, total, len(results))
    progress.write()
    block = None if args.screen or len(todo) < 2 else pair_block([c for c, _, _ in todo], args.gateway)
    # The --order file's sequence, not the first candidate's: a reused incumbent cell keeps its place. #2105.
    at = {c.id: i for i, c in enumerate(cases)}
    order = sorted(dict.fromkeys(c.id for _, _, mine in planned for c in mine), key=lambda k: at.get(k, len(at)))
    segments = paired_segments(order, [rest for _, _, rest in todo], block, key=lambda c: c.id)
    eye.stop_cases = look_cases(getattr(args, "stop_cells", None), block, len(todo))
    if block:
        print(f"── paired order: {block} case(s) per candidate in turn", flush=True)
    kept = [{"race": races[runner.candidate]} if runner.candidate in races else {} for _, runner, _ in todo]
    stopped = None
    eye.yielder = yields_to_serving(outdir)
    fresh, control = len(results), (todo[0][1].candidate if len(todo) > 1 and not args.screen else "")
    try:
        with watch.asks_pause(eye):
            for i, mine in segments:
                candidate, runner, _ = todo[i]
                with _served(candidate) as launched:
                    if launched:
                        launches[runner.candidate] = ds4.launch_text(launched["launch"])
                    _run_candidate(args, candidate, runner, mine, results, outdir, evicted, ladder,
                                   eye, ckpt, progress, kept[i], block != 1, pooled)
                silent = incumbent_silent(results, control, fresh) if control else ""
                if silent:
                    raise watch.Silent(silent)
    except watch.Stop as exc:
        stopped = exc
        if isinstance(exc, watch.Deferred) and outdir:
            watch.ask_pause(outdir, exc.reason)
        elif getattr(args, "queue_item", False) and exc.kind == watch.STOP_TIME:
            from harness import job_procs
            job_procs.item_ended()
        print(f"\n{exc.why}", file=sys.stderr, flush=True)
    finally:
        if eye.yielder is not None:
            eye.yielder.close()
    if isinstance(stopped, watch.Silent):
        from harness import cuts
        cuts.cut("incumbent_silent_cases", f"{args.modality}: {control} answered nothing",
                 kept=len(results) - fresh, dropped=eye.left_cases())
        if outdir:
            watch.mark_stop(outdir, watch.INCUMBENT_SILENT)
        progress.write(run_state.W_STOPPED, stopped.why, kind=stopped.kind)
        return watch.SILENT
    state, why = (run_state.W_PAUSED, stopped.why) if stopped else (run_state.W_DONE, "")
    kind = stopped.kind if stopped else ""
    code = watch.PAUSED if stopped else 0

    if not results:
        if stopped:
            progress.write(state, why, kind=kind)
            return code
        raise SystemExit("nothing ran: no candidate matched any case")

    shared = co_tenants(specs)
    flag_co_tenants(results, shared)
    report(summarize(results), resolved)
    ece_withheld(results)
    if args.modality in REPO_MODALITIES:
        sized_text = size_report(cases, results)
        if sized_text:
            print(f"\n{sized_text}")
    from harness import memory_store as ms
    validation = case_validation(args.modality, cases, results, ms.this_machine()["fingerprint"])
    client = environment.capture()
    serving, away = serving_machine(completion.served(), ms.this_machine()["fingerprint"])
    if away:
        print(f"\nserved by {serving}, not this machine: the receipt records that host and "
              f"leaves this one's accelerator, pressure and swap out", file=sys.stderr)
        warn_unfiled(serving)
    if outdir:
        # The RECEIPT: what this run was, so a later run can be told apart
        # from it before anyone ranks the two together. See core.comparable().
        receipt = Receipt(
            modality=args.modality,
            case_ids=tuple(sorted({c.id for c in cases})),
            repeat=args.repeat,
            sampling=effective_sampling(args.modality, candidates),
            gateway=args.gateway,
            adherence=getattr(args, "adherence", "") or "",
            tier="screen" if getattr(args, "screen", False) else "measure",
            accelerator="" if away else accelerator_id(),
            instruments=instruments(candidates, args.modality),
            engines=engines(candidates),
            where="" if away else where_id(),
            swap_used_mb=0 if away else swap_used_mb(),
            pressure={} if away else pressed.as_dict(),
            cases_digest=cases_digest(cases),
            split=side, split_version=holdout.version(args.modality),
            methods=method_receipts(specs),
            devices=devices(results),
            launch=launches,
            max_tokens=budget,
            knobs=knobs.settings(args.modality, overrides),
            router_swaps=evicted,
            pool_full=pooled,
            budget_ladder=ladder,
            yield_stop={todo[i][1].candidate: k["stop"] for i, k in enumerate(kept) if k.get("stop")},
            reply_cap=reply_caps(specs, caps),
            engine_timeout=engine_reruns(clocks, planned),
            resolved=resolved,
            machine=serving,
            served=served_shapes(specs, resolved, completion.served(), away, args.gateway),
            template=effective_template(args.modality, candidates),
            requests=sent_requests(planned),
            contexts=context_receipts(planned),
            server_sampling=server_sampling(specs),
            co_tenancy=shared,
            validation=validation,
            harness="" if harness == "patch" else harness)
        now = time.time()
        ids = candidate_ids(specs, args.modality)
        for r in results:
            r.candidate_id = ids.get(r.candidate)
        stamped = receipt.as_dict()
        if stopped:
            # Stored at the path the finished run replaces, so its rows are kept and never doubled. #813.
            stamped["progress"] = {"state": state, "why": why, "done": len(results), "total": total}
        environment_ = {**serving_environment(client, serving, away, served_builds(completion.served())),
                        "identities": served_identities(specs, idents, completion.served(),
                                                        ms.this_machine()["fingerprint"], args.gateway)}
        if eye.yields or eye.cuts:
            environment_["serving_yields"] = {"count": eye.yields, "seconds": round(eye.yield_s, 3), "cut": eye.cuts}
        if taken:
            fresh = sum(len(m) for c, _, m in planned if c == taken["spec"])
            environment_["reused"] = {key: {"digest": taken["digest"], "reused": len(taken["cells"]),
                                            "fresh": fresh, "runs": taken["runs"]}
                                      for key, spec in specs.items() if spec == taken["spec"]}
        payload = {"generated": time.strftime("%Y-%m-%dT%H:%M:%S",
                                              time.localtime(now)),
                   "environment": environment_,
                   "receipt": stamped,
                   # A name is a label and can drop the repo org; the spec
                   # runs. #337.
                   "specs": specs,
                   "summary": {k: {**v, **({"screen_until": untils[k]} if k in untils else {}),
                                   **({screen_race.KEY: races[k].record()} if k in races and races[k].cases else {}),
                                   **({"screen_caveat": caveat} if caveat else {})}
                               for k, v in summarize(results).items()},
                   "rows": [export_row(r) for r in results]}
        # Replaced whole, so a kill mid-write leaves the export before it, never a torn one. #1758.
        tmp = outdir / "results.json.tmp"
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        atomic_file.replace(tmp, outdir / "results.json")
        run_id = store_run(outdir, payload, now)
        print(f"\nartifacts + results.json in {outdir}; stored as run {run_id}")
        progress.write(state, why, run_id, kind=kind)
    return code


def planned_seconds(args, planned, budget: int, ladder, total: int, requested=None) -> dict:
    """receipt key -> planned seconds per case: --plan-s per requested candidate, else its stored mean here, else --budget-min. #810, #1134."""
    given = getattr(args, "plan_s", None) or []
    requested = [c for c, _, _ in planned] if requested is None else list(requested)
    if given and len(given) != len(requested):
        raise SystemExit(f"--plan-s given {len(given)} time(s) for {len(requested)} candidate(s)")
    by = dict(zip(requested, given))
    stated = getattr(args, "budget_min", None)
    out = {}
    for candidate, runner, _ in planned:
        each = by[candidate] if given else stored_seconds(args.modality, runner.candidate, budget, ladder)
        if each is None and stated and total:
            each = stated * 60.0 / total
        out[runner.candidate] = each
    return out


def stored_seconds(modality: str, key: str, budget: int, ladder) -> float | None:
    """A receipt key's mean seconds per case in this lane on this machine at this reply budget."""
    from harness import memory_store as ms
    from harness import power, runs
    conn = ms.connect()
    try:
        return power.mean_seconds(conn, modality, key, (budget, tuple(ladder or ())), runs.here(conn))
    finally:
        conn.close()


def restored_result(row: dict) -> core.Result:
    from dataclasses import fields
    names = {f.name for f in fields(core.Result)}
    return core.Result(**{k: v for k, v in row.items() if k in names})


def serving_machine(seen: dict, here: str) -> tuple[str, bool]:
    """(the fingerprint of the host that served, whether it is another one) from the replies. #697."""
    from harness import machine
    away, home = set(), False
    for (gw, _), got in seen.items():
        named = [m for m in (got.get("machines") or [got.get("machine")]) if m]
        for m in named:
            if m != here:
                away.add(m)
            else:
                home = True
        if not named and not machine.is_loopback(gw):
            away.add(f"unknown: {gw} did not name its machine")
    if not away:
        return here, False
    if home:
        # A node that answered part of a run and this machine the rest is two exams. #684.
        away.add(here)
    if len(away) == 1:
        return away.pop(), True
    return "unknown: several hosts served (" + ", ".join(sorted(away)) + ")", True


def warn_unfiled(serving: str) -> None:
    """Say so when the host that served has no fingerprint, so the run is stored under no machine. #781."""
    from harness import machine, nodes
    if machine.parse_fingerprint(serving):
        return
    tail = "so it is stored with no machine and adopt, fit and power never read it"
    if serving.startswith("node:"):
        name = serving.removeprefix("node:")
        print(f"\nwarning: node {name} served this run but has no machine fingerprint, {tail}. "
              f"Set `machine:` for {name} in {nodes.path()} (`python -m harness.nodes fingerprint` "
              f"on the node prints it) and restart the gateway.", file=sys.stderr)
        return
    print(f"\nwarning: the host that served this run is unknown ({serving}), {tail}.", file=sys.stderr)


def content_identity(lane: str, spec: str, budget: int, ladder, overrides, cases, harness: str = "patch") -> dict:
    """The candidate's content identity; a failure to read it leaves the digest empty, never the run. #1094."""
    from harness import identity
    try:
        return identity.of(lane, spec, budget=budget, ladder=ladder, overrides=overrides, cases=cases,
                           repo_harness=harness)
    except Exception as exc:  # noqa: BLE001 - an unreadable identity only disables reuse
        return {"digest": "", "cases": {}, "parts": {}, "timing": {}, "unresolved": [f"{type(exc).__name__}: {exc}"]}


def served_identities(specs: dict, idents: dict, seen: dict, here: str, gateway: str | None = None) -> dict:
    """receipt key -> identity, emptied of its digest and bytes when the replies name another host than it was read for. #1652."""
    named = {model: got for (_, model), got in seen.items()}
    out = {}
    for key, spec in specs.items():
        if spec not in idents:
            continue
        ident = idents[spec]
        part = (ident.get("parts") or {}).get("served") or {}
        want = part.get("host") or here
        hosts = set((named.get(_sent_as(text_spec(spec), gateway)) or {}).get("machines") or ()) \
            if text_candidate(spec) else set()
        if ident.get("digest") and (hosts - {want} or (want != here and not hosts)):
            said = ", ".join(sorted(hosts)) or "no host"
            ident = {**ident, "digest": "",
                     "parts": {**ident["parts"], "served": {"engine": part.get("engine", ""), "host": said}},
                     "unresolved": [*ident.get("unresolved", []),
                                    f"served: the replies named {said}, the identity was read for {want}"]}
        out[key] = ident
    return out


def combined_identity(ident: dict) -> str:
    from harness import identity
    return identity.combined(ident)


def reused_cells(path, idents: dict, cases) -> dict:
    """{"spec", "digest", "cells", "runs"} a --reuse file names, when its digest is the incumbent's here and now. #1094."""
    if not path:
        return {}
    from harness import reuse
    got = reuse.read(path)
    spec, digest = got.get("spec", ""), got.get("digest", "")
    now = (idents.get(spec) or {}).get("digest", "")
    if not digest or digest != now:
        print(f"── reuse refused: {spec or path}'s identity is {now[:12] or 'unreadable'} here, "
              f"the plan's was {digest[:12] or 'none'}; every incumbent cell runs", file=sys.stderr, flush=True)
        return {}
    from harness import holdout
    ids, mine = {c.id for c in cases}, idents[spec].get("cases") or {}
    # A cell is skipped only if its case and the request it is sent are the ones the stored draw answered.
    cells = sorted(c for c, ref in (got.get("cells") or {}).items()
                   if c in ids and len(ref) > 5 and ref[5] and ref[5] == mine.get(holdout.base_id(c)))
    return {"spec": spec, "digest": digest, "cells": cells, "runs": got.get("runs") or {}} if cells else {}


def serving_environment(client: dict, serving: str, away: bool, builds=()) -> dict:
    """The receipt environment: the serving host's identity and llama.cpp build, the client's capture beside it. #697, #1607."""
    if not away:
        return client
    from harness import machine
    got = {**machine.parse_fingerprint(serving), "client": client}
    return {**got, "versions": {"llama.cpp": ",".join(builds)}} if builds else got


def served_builds(seen: dict) -> list[str]:
    """Every llama.cpp build the replies' x-sohot-engine-build named. #1607."""
    return sorted({b for got in seen.values() for b in (got.get("builds") or ()) if b})


def _sent_as(spec: str, gateway: str | None) -> str:
    """The model name a text spec's requests carry, which is how its replies are keyed. #697."""
    from harness import serving
    try:
        return serving.route(spec, gateway or "").model
    except Exception:  # noqa: BLE001 - an unroutable spec keeps its own name
        return spec.partition(",")[0].strip()


def served_shapes(specs: dict, resolved: dict, seen: dict, away: bool,
                  gateway: str | None = None) -> dict:
    """receipt key -> the model, context and slots its text candidate was served with. #697."""
    named = {model: got for (_, model), got in seen.items()}
    out = {}
    for key, spec in specs.items():
        if not text_candidate(spec):
            continue
        said = named.get(_sent_as(text_spec(spec), gateway)) or {}
        shape = {"model": said.get("model") or ("" if away else resolved.get(key, "")),
                 "ctx": said.get("ctx"), "slots": said.get("slots"),
                 "llama.cpp": ",".join(said.get("builds") or ())}
        if not away and not (shape["ctx"] or shape["slots"]):
            shape["ctx"] = _served_ctx(spec)
            try:
                shape["slots"] = context.served_slots(spec)
            except Exception:  # noqa: BLE001 - a receipt must not fail a finished run
                shape["slots"] = None
        got = {k: v for k, v in shape.items() if v}
        if got:
            out[key] = got
    return out


def _servable(candidate: str) -> None:
    """Refuse before anything runs when ds4-server or vLLM cannot serve this candidate. #611, #960."""
    if kind_of(candidate) == VLLM_KIND:
        from harness import vllm
        if not vllm.available():
            raise SystemExit(f"{candidate} is not served: no vLLM engine here: {vllm.absent()}")
        return
    if kind_of(candidate) != DS4_KIND:
        return
    try:
        ds4.preflight(candidate)
    except (ds4.Unservable, ValueError) as exc:
        raise SystemExit(f"{candidate} is not served: {exc}") from None


@contextlib.contextmanager
def _served(candidate: str):
    """The ds4-server launch a ds4 candidate runs against, started for it if none is up; a vLLM one's server likewise."""
    if kind_of(candidate) == VLLM_KIND:
        from harness import vllm
        try:
            with vllm.serving(candidate.partition(",")[0]):
                yield None
        except vllm.Unservable as exc:
            raise SystemExit(f"{candidate} is not served: {exc}") from None
        return
    if kind_of(candidate) != DS4_KIND:
        yield None
        return
    try:
        with ds4.serving(candidate) as state:
            yield state
    except ds4.Unservable as exc:
        raise SystemExit(f"{candidate} is not served: {exc}") from None


#: Cases per candidate in turn when the candidates' models cannot all be held at once. #816.
PAIR_BLOCK = 10


def _home(candidate: str, gateway: str) -> tuple[str, str, int | None]:
    """(server, model, how many models that server holds at once, None for no limit) for a candidate."""
    from harness import serving
    try:
        base, model = delegate.upstream(serving.route(candidate, gateway))
        engine = serving.engine_at(base) if model else None
    except Exception:  # noqa: BLE001
        return "", "", None
    if engine is None:
        return "", "", None
    if engine == serving.LLAMACPP:
        return serving.bare(base), model, context.recorded_models_max() if serving.loopback(base) else 1
    return serving.bare(base), model, 1


def pair_block(candidates, gateway: str, home=_home) -> int | None:
    """Cases per candidate in turn: 1 when every model stays resident, PAIR_BLOCK when a turn reloads, None for candidate-major. #816."""
    if any(kind_of(c) in (DS4_KIND, VLLM_KIND) for c in candidates):
        return None   # one ds4-server or vLLM server per candidate, started and stopped around its cases
    held: dict = {}
    for c in candidates:
        base, model, cap = home(c, gateway)
        if base and model:
            held.setdefault(base, [cap, set()])[1].add(model)
    fits = all(cap is None or len(models) <= cap for cap, models in held.values())
    return 1 if fits else PAIR_BLOCK


#: Fresh incumbent rows, every one harness_error, after which a paired run stops as no comparison. #1656.
SILENT_CASES = 5


def incumbent_silent(results, key: str, since: int = 0, n: int | None = None) -> str:
    """Why the paired run stops: `key` answered none of its first `n` cases this run, every one harness_error; or ""."""
    n = SILENT_CASES if n is None else n
    mine = [r for r in results[since:] if r.candidate == key]
    if len(mine) < n or any(r.failure_class != reasons.HARNESS_ERROR for r in mine):
        return ""
    return (f"stopped: the incumbent {key} answered none of its first {len(mine)} case(s), every one "
            f"harness_error ({(mine[0].detail or '').strip()[:240]}); no comparison to make (#1656)")


def look_cases(cells: int | None, block: int | None, candidates: int) -> int | None:
    """Case runs a launch takes before its look: `cells` rounded up to whole paired blocks, once per candidate. #2167."""
    if not cells or cells < 1:
        return None
    return -(-cells // (block or 1)) * (block or 1) * max(1, candidates)


def paired_segments(order, rest, block, key=lambda c: c) -> list[tuple[int, list]]:
    """(candidate index, its cases) in run order: `block` case ids at a time, each candidate in turn. #816."""
    if not block:
        return [(i, mine) for i, mine in enumerate(rest) if mine]
    at = {k: n for n, k in enumerate(order)}
    out: list[tuple[int, list]] = []
    for start in range(0, len(order), block):
        for i, mine in enumerate(rest):
            got = [c for c in mine if start <= at.get(key(c), -1) < start + block]
            if not got:
                continue
            if out and out[-1][0] == i:
                out[-1][1].extend(got)
            else:
                out.append((i, got))
    return out


def _run_candidate(args, candidate, runner, mine, results, outdir, evicted=None,
                   ladder=(), eye=None, ckpt=None, progress=None, kept=None, reload=True, pooled=None) -> None:
    """Run `mine`; `kept` carries the candidate's warm-up and router watch between turns of a paired run. #816."""
    if not mine:
        return
    before = completion.pool_full_counts()
    try:
        _run_turn(args, candidate, runner, mine, results, outdir, evicted, ladder, eye, ckpt, progress,
                  {} if kept is None else kept, reload)
    finally:
        retried, lost = (a - b for a, b in zip(completion.pool_full_counts(), before))
        if (retried or lost) and pooled is not None:
            seen = pooled.setdefault(runner.candidate, {"retried": 0, "lost": 0})
            seen["retried"] += retried
            seen["lost"] += lost
            print(f"  a full llama-server pool failed requests of {runner.candidate}: {seen['retried']} "
                  f"retry(ies) sent, {seen['lost']} request(s) lost so far (#755)", file=sys.stderr)


def yields_to_serving(outdir):
    """A serve_lease.Yielder when this run holds this machine's lock or a node's, so a delegation there preempts it. #1556, #1689."""
    import os

    from harness import exclusive, serve_lease
    node = os.environ.get(exclusive.NODE_HELD_ENV) or ""
    if node:
        return serve_lease.Yielder(outdir, node=node)
    if os.environ.get(exclusive.HELD_ENV) != "1":
        return None
    return serve_lease.Yielder(outdir)


def _rewarm(runner, kept, eye) -> bool:
    """After a yield the lane's model may have taken the router: warm again, outside any case, and watch afresh."""
    if kept.get("yields", 0) == eye.yields:
        return False
    kept["yields"] = eye.yields
    if kept.get("held"):
        kept["held"].rest()
    kept["cold"] = None
    try:
        warm(runner)
    except RunnerError as exc:
        kept["cold"] = exc
    return True


def _attempt(eye, key: str, case_id: str, run_case, *args, **kw):
    """The case's row, or None when a delegation had it cut: that row is the harness's, thrown away, never the model's,
    and the case runs again after the yield. A row that ran beside a delegation says so. #1556."""
    yielder = eye.yielder
    if yielder is None:
        return run_case(*args, **kw)
    hit = []

    def asked() -> bool:
        if yielder.cut_asked():
            hit.append(True)
        return bool(hit)
    row = None
    with completion.cutting(asked):
        try:
            row = run_case(*args, **kw)
        except completion.ServingCut:
            # A runner that lets a CompletionError out; one that rows it is thrown away below.
            if not hit:
                raise
    # Taken either way: a case that ended before the cut landed keeps its row, and the next boundary yields.
    said = yielder.cut_done() if yielder.cut_asked() else {}
    if hit:
        eye.cut(key, case_id, said.get("why", ""))
        return None
    eye.finished(key, case_id)
    beside = yielder.contended()
    if beside:
        row.metrics["co_tenancy"] = len(beside)
        lanes = ", ".join(sorted({str(b.get("lane") or "?") for b in beside}))
        row.warnings.append(f"{len(beside)} delegation(s) ({lanes}) answered beside this case: its timing is contended")
    return row


def _race_cut(race, key: str) -> None:
    """Record the cases a stopped race did not ask: a decline is the futility limit binding, a pass the promise one. #2166."""
    from harness import cuts
    what = f"{key}: raced {race.cases} of {race.plan.cap} case(s), P {race.p:.3f}"
    if race.decision == screen_race.PASS:
        cuts.cut("screen_promise", what, kept=race.cases, dropped=race.plan.cap - race.cases)
    elif race.decision == screen_race.DECLINE:
        cuts.cut("screen_futility", what, kept=race.cases, dropped=race.plan.cap - race.cases)


def _run_turn(args, candidate, runner, mine, results, outdir, evicted, ladder, eye, ckpt, progress,
              kept, reload) -> None:
    eye = eye or watch.Watch()
    cut_ok = getattr(runner, "cuttable", True)
    # A pause due now is taken before a warm-up loads the model for nothing.
    eye.before(runner.candidate, cuttable=cut_ok)
    runner.screening = bool(args.screen)
    first = "base" not in kept
    if first:
        kept["base"], kept["model"] = router.upstream_for(candidate, args.gateway)
        kept["lost"] = []
        print(f"\n── {runner.candidate}", flush=True)
    base, model = kept["base"], kept["model"]
    if first or reload:
        # A turn that reloads watches only its own span, so the planned swap between turns is not an eviction.
        kept["held"] = router.Watch(model, base=base) if model else None
        # A cold load is not the case's to pay for in any tier; a failed one is every case's. #406, #694.
        kept["cold"] = None
        try:
            warm(runner)
        except RunnerError as exc:
            kept["cold"] = exc
        kept["yields"] = eye.yields
    if first:
        kept["ctx"] = _served_ctx(candidate)
        kept["count"] = (_served_tokens(base, model)
                         if kept["ctx"] and base and model else None)
        set_served(runner, kept["ctx"], kept["count"])
        # A screen asks whether it runs; decide is not streamed, so nothing could stop it. #1127.
        if not getattr(args, "screen", False) and hasattr(_traced(runner), "stop_tokens") and args.modality != "decide":
            kept["stop"] = yield_point(args.modality, candidate)
    held, cold, ctx, count = kept["held"], kept["cold"], kept["ctx"], kept["count"]
    try:
        for case in mine:
            tries = 0
            while True:
                eye.before(runner.candidate, case.id, cut_ok)
                if _rewarm(runner, kept, eye):
                    cold = kept["cold"]
                    eye.restart(runner.candidate, case.id, cut_ok)
                if not tries:
                    stop = _case_stop(kept.get("stop"), case, outdir)
                tries += 1
                row = _attempt(eye, runner.candidate, case.id, _one_case,
                               runner, case, held, cold, ladder, ctx, count, outdir, stop=stop)
                if row is not None:
                    break
            results.append(row)
            wall = eye.lap(runner.candidate)
            if ckpt is not None:
                ckpt.add(export_row(results[-1]), wall)
            if progress is not None:
                progress.case_done()
            race = kept.get("race")
            if race is not None and (row.failure_class or "") not in reasons.NEVER_RAN and race.add(case.id, bool(row.passed)):
                print(f"  {race.line()}: {race.decision}", flush=True)
                _race_cut(race, runner.candidate)
                break
    finally:
        new = [s for s in (held.swaps if held else []) if not any(s is x for x in kept["lost"])]
        kept["lost"].extend(new)
        if new and evicted is not None:
            evicted[runner.candidate] = kept["lost"]
            print(f"  router evicted {model} {len(kept['lost'])} time(s) during this run; "
                  f"it will not be ranked", file=sys.stderr)


#: Seconds a warm-up waits for a gateway that refuses connections (a router restarting) before every case fails. #1181.
GATEWAY_DOWN_WAIT_S = 120.0
#: How often a warm-up asks a refusing gateway again. #1181.
GATEWAY_DOWN_POLL_S = 1.0


def warm(runner, clock=None, sleep=None) -> None:
    """runner.warm(), asking again for up to GATEWAY_DOWN_WAIT_S while nothing listens at the gateway. #1181."""
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    end = None
    while True:
        try:
            return runner.warm()
        except RunnerError as exc:
            if not completion.unreachable(exc):
                raise
            now = clock()
            if end is None:
                end = now + GATEWAY_DOWN_WAIT_S
                print(f"  {exc}; waiting up to {GATEWAY_DOWN_WAIT_S:g} s for it to answer",
                      file=sys.stderr, flush=True)
            if now >= end:
                from harness import cuts
                cuts.cut("gateway_down_wait", f"warm-up of {getattr(runner, 'candidate', '')} at a refusing gateway",
                         kept=0, dropped=1)
                raise
            sleep(GATEWAY_DOWN_POLL_S)


def _traced(runner):
    """The text runner whose requests a case's trajectory is read from, under any method wrapping it. #921."""
    while runner is not None and not isinstance(getattr(runner, "trajectories", None), list):
        runner = getattr(runner, "base", None)
    return runner


def _case_stop(point: dict | None, case, outdir) -> int | None:
    """The stop point this case runs under: none for the explored share, which runs to the budget and extends the curve. #1127."""
    from harness import yield_stop
    if not point or point.get("tokens") is None:
        return None
    point.setdefault("explore", yield_stop.EXPLORE_SHARE)
    if yield_stop.explored(case.id, outdir.name if outdir else "", point["explore"]):
        point.setdefault("explored", []).append(case.id)
        return None
    return point["tokens"]


def _one_case(runner, case, held, cold, ladder, ctx, count, outdir, stop=None):
    set_stop(runner, stop)
    traced = _traced(runner)
    if traced is not None:
        traced.trajectories = []
    if held:
        held.look(case.id, "start")
    if cold:
        r = runner.failed(case, cold)
    elif ladder:
        r = climb(runner, case, rungs_for(ladder, ctx, case.prompt, case.context, count=count, stop=stop))
    else:
        r = runner.run(case)
    if held:
        held.look(case.id, "end")
    core.stamp_stratum(r, case)
    private.withhold_detail(r, case)
    mark = "pass" if r.passed else "FAIL"
    note = "" if r.passed else f"  {r.detail}"
    warn = f"  ({len(r.warnings)} warn)" if r.warnings else ""
    first = ("" if r.ttft_s is None else
             f"  ttft {r.ttft_s:.2f}s{' cold' if r.cold else ''}")
    print(f"  {mark}  {r.seconds:6.2f}s  {case.id}{warn}{first}{note}",
          flush=True)
    if outdir and r.output:
        f = outdir / runner.artifact(
            case, TEXT_SUFFIX.get(case.modality, ".txt"))
        f.write_text(r.output, encoding="utf-8")
        r.artifact_path = str(f.resolve())
    if outdir and traced is not None and traced.trajectories:
        # Every row's, a cut-off one too: the reasoning is the only record of what it was doing. #921.
        (outdir / runner.artifact(case, TRAJECTORY_SUFFIX)).write_text(json.dumps(
            {"case": case.id, "candidate": runner.candidate, "passed": bool(r.passed),
             "failure_class": r.failure_class, "requests": traced.trajectories}, indent=1),
            encoding="utf-8")
    if case.private:
        # The reply stays in the run dir on this machine; the row carries no text. #654.
        r.output = None
    return r


def _served_ctx(candidate: str) -> int | None:
    """The per-slot context a candidate is served at, which caps its ladder; None when unknown. #668."""
    try:
        return context.served_ctx(candidate)
    except Exception:  # noqa: BLE001
        return None


def export_row(r) -> dict:
    """A results.json row; `artifact` is the deprecated pre-#463 field."""
    return {**vars(r), "artifact": r.output if r.output is not None
            else r.artifact_path}


def candidate_ids(specs: dict, lane: str) -> dict:
    """receipt key -> the candidates row this run's spec for it is. #429."""
    from harness import candidates as C
    from harness import memory_store as ms
    conn = ms.connect()
    try:
        return {key: C.ensure(conn, spec, key=key, lane=lane)
                for key, spec in specs.items()}
    finally:
        conn.close()


def store_run(outdir, payload: dict, at: float) -> int | None:
    """The run and its rows into the store; results.json is the export. #410."""
    from harness import memory_store as ms
    from harness import runs, workqueue
    conn = ms.connect()
    try:
        # The run and its job in one commit: a death between them must not store a run its job cannot find. #1758.
        run_id = runs.record(conn, outdir, payload, at=at, commit=False)
        workqueue.link_run(conn, run_id)
        conn.commit()
        return run_id
    finally:
        conn.close()


def devices(results) -> dict:
    """receipt key -> the "device:attention" pairs its rows answered on, where a runner said. #604."""
    seen: dict = {}
    for r in results:
        rt = getattr(r, "runtime", None) or {}
        if rt.get("device"):
            seen.setdefault(r.candidate, set()).add(f"{rt['device']}:{rt.get('attn') or 'default'}")
    return {k: ",".join(sorted(v)) for k, v in seen.items()}


def engines(candidates) -> dict:
    """Which server answered each text candidate. #295."""
    from harness import serving
    return {c: serving.engine_for(text_spec(c)) for c in candidates
            if text_candidate(c)}


def instruments(candidates=(), modality: str = "") -> dict:
    """What measured this run, for the receipt. See core.Receipt.instruments.

    Best effort by design: a receipt must not fail a finished run, and an
    instrument nobody could name is recorded as absent rather than as a
    mismatch -- comparable() compares only the keys both runs carry.
    """
    found = {}
    try:
        from harness import proc
        found["peak"] = proc.PEAK_METHOD
    except Exception:  # noqa: BLE001
        pass
    try:
        from harness.checks import ocr
        found["ocr"] = ocr.available_backend() or ""
    except Exception:  # noqa: BLE001
        pass
    try:
        # WHICH SERVER PRODUCED THE TOKENS. Without it two runs across
        # different engines look like the same exam to comparable(). Issue #190.
        from harness import serving
        found["serving"] = ("+".join(sorted(set(engines(candidates).values())))
                            or serving.text_engine())
    except Exception:  # noqa: BLE001
        pass
    try:
        found["ear"] = "+".join(sorted({ear_of(c) for c in candidates if kind_of(c) == "tts"}))
    except ValueError as exc:
        found["ear"] = f"unknown ear: {exc}"
    if modality in speech_check.WER_LANES:
        found["wer"] = speech_check.NORMALISER
    return {k: v for k, v in found.items() if v}


def ear_of(candidate: str) -> str:
    """The transcriber that reads a tts candidate back, as audio.transcriber labels it. #730."""
    return audio.ear_label(_options_of(candidate).get("ear", "server"))


#: Below this, wall-clock is not comparable with a quiet machine. #283.
FREE_PCT_WARN = 25


def swap_used_mb() -> int:
    """Swap in use, or 0 if it cannot be told. Descriptive only. #283."""
    try:
        return int(environment.capture().get("swap_used_mb") or 0)
    except Exception:  # noqa: BLE001 - a receipt must not fail a finished run
        return 0


def winner_for(modality: str, conn=None) -> str:
    """The candidate the stored runs say won this lane. #148 phase 5.

    RAISES WHEN NOTHING MEASURED IT: a lane built around the current winner
    that falls back to a typed constant is the constant again.
    """
    from harness import memory_store as ms
    from harness import winners
    close = conn is None
    conn = conn or ms.connect()
    try:
        best = winners.beaten_in(conn) or winners.from_receipts(conn)
    finally:
        if close:
            conn.close()
    got = best.get((modality or "").strip().lower())
    if not got:
        raise SystemExit(
            f"--from-winners: no stored run of the current {modality!r} exam names a winner, "
            f"so there is nothing to build a run around. "
            f"Measure the lane first, or pass --candidates explicitly.")
    return got["candidate"]


def warn_if_pressed(got=None, out=None):
    """Warn before the numbers appear if the machine is not quiet. #283."""
    import sys
    from harness import pressure
    got = pressure.sample() if got is None else got
    why = ""
    if got.alarming:
        why = f"macOS reports memory pressure level {got.level}"
    elif got.free_pct is not None and got.free_pct <= FREE_PCT_WARN:
        why = f"{got.free_pct}% of memory free"
    if why:
        print(f"\nWARNING: {why}. Wall-clock numbers from this run are not "
              f"comparable with ones taken on a quiet machine; peak memory is "
              f"unaffected.", file=out or sys.stderr, flush=True)
    return got


def where_id() -> str:
    """The receipt's `where` field, empty if it cannot be told. Same rule as
    accelerator_id: a receipt must not fail a finished run, and an unknown
    place is read as unknown rather than as a mismatch."""
    try:
        from harness import machine
        return machine.where()
    except Exception:  # noqa: BLE001
        return ""


def accelerator_id() -> str:
    """The receipt's accelerator field. `<kind>:<name>`, or empty if the
    machine cannot be asked -- an empty field is treated as unknown by
    comparable() rather than as a mismatch."""
    try:
        from harness import machine
        acc = machine.detect().accelerator
    except Exception:  # noqa: BLE001 - a receipt must not fail a finished run
        return ""
    return f"{acc.kind}:{acc.name}" if acc.kind else ""


def compare_across(axis: str, loaded: list) -> int:
    """A sweep over ONE axis, compared cell by cell rather than ranked.

    comparable() refuses these runs, correctly: two sampling settings are two
    exams and must not share a leaderboard. Asking what the axis DOES is the
    opposite question, so this is a named exception and not a bypass -- a run
    differing on a SECOND axis is still refused, because a sweep whose
    configurations differ in two ways cannot say which one moved the result.
    """
    from harness import paired

    if not paired.is_axis(axis):
        print(f"unknown axis {axis!r}; one of {', '.join(paired.AXES)}, or knobs.<name>")
        return 1
    base_file, base, _, base_rows = loaded[0]
    for f, receipt, _, _ in loaded:
        why = core.contaminated(receipt)
        if why:
            print(f"REFUSED: {f} cannot be compared -- {why}.")
            return 1
    for f, receipt, _, rows in loaded[1:]:
        differs = paired.differences(base, receipt)
        if axis not in differs:
            print(f"REFUSED: {base_file} and {f} agree on {axis}, so there is "
                  f"nothing to sweep. Nothing varied.")
            return 1
        extra = [d for d in differs if d != axis]
        if extra:
            print(f"REFUSED: {base_file} and {f} differ on {', '.join(extra)} "
                  f"as well as {axis}. A sweep that varies two things cannot "
                  f"say which one moved the result.")
            return 1
        print(f"\n{axis}: {paired.value(base, axis)!r} -> {paired.value(receipt, axis)!r}")
        print(f"  {'candidate':34} {'lost':>5} {'gained':>7} {'same':>6} "
              f"{'p':>7}  verdict")
        # A timeout axis is what decides a timeout row, so those rows are judged there. #693.
        unjudged = paired.UNJUDGED_ON_A_TIMEOUT_AXIS if "timeout" in axis else paired.UNJUDGED
        for cell in paired.cells(base_rows, rows, unjudged):
            print(f"  {cell.candidate:34} {cell.lost:5d} {cell.gained:7d} "
                  f"{cell.unchanged:6d} {cell.p:7.2f}  {cell.verdict}"
                  + (f"  ({cell.unjudged} timed out or never ran, not counted)" if cell.unjudged else ""))
    print("\n  Paired by case and repeat index. p is the exact McNemar test on "
          "discordant\n  cells; concordant cells carry no information about a "
          "change.")
    return 0


def compare_runs(files: list[str], across: str = "") -> int:
    """Put two or more finished runs in one table -- or refuse to.

    `comparable()` has existed and been tested since the receipts were added,
    and nothing called it. A guard that nothing invokes is a function.

    Refusing is the feature. Rows have been ranked here across runs with
    different sampling and different candidate sets, and the reader had no way
    to know.
    """
    import json

    loaded = []
    for f in files:
        data = stored_receipt(f)
        try:
            data = data or json.loads(Path(f).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"cannot read {f}: {exc}")
            return 1
        raw = data.get("receipt")
        if not raw:
            print(f"{f} carries no receipt, so it cannot be compared with "
                  f"anything. Runs written before receipts existed are in this "
                  f"state; re-run to get one.")
            return 1
        loaded.append((f, Receipt.from_dict(raw),
                       data.get("summary") or {},
                       data.get("rows") or []))

    first_file, first, _, _ = loaded[0]
    if across:
        return compare_across(across, loaded)
    for f, receipt, _, _ in loaded[1:]:
        ok, why = comparable(first, receipt)
        if not ok:
            print(f"REFUSED: {first_file} and {f} are not comparable -- {why}.")
            print("Ranking them in one table would compare two different exams.")
            return 1

    merged: dict = {}
    for f, _, summary, _ in loaded:
        for name, row in summary.items():
            # Same candidate in two comparable runs: keep them apart by file,
            # since two samples of one candidate is a repeat, not a duplicate.
            key = name if name not in merged else f"{name} ({Path(f).parent.name})"
            merged[key] = row
    report(merged)
    return 0


def stored_receipt(f) -> dict | None:
    """The stored run a path names (its dir or its results.json), or None."""
    from harness import memory_store as ms
    from harness import runs
    p = Path(f)
    where = p.parent if p.name == "results.json" else p
    conn = ms.connect()
    try:
        return runs.receipt_at(conn, where)
    finally:
        conn.close()


def resolve_outdir(out: str | None, modality: str) -> Path:
    """Where this run's artifacts and results.json go.

    Always somewhere, and always the same shape. --out used to be REQUIRED for
    any lane that writes a file, so every invocation in this repo's history
    picked a directory by hand -- .logs/img, .logs/voices, .logs/ev-svg-fair --
    and none of them agreed.
    """
    if out:
        return Path(out)
    return paths.new_run(modality)


def split_candidates(raw: str) -> list[str]:
    """Split a candidate list on commas, keeping engine options attached.

    `mflux:z-image-turbo,quantize=4,local-mid` is two candidates, not three:
    a chunk containing '=' belongs to the candidate before it.
    """
    out: list[str] = []
    for chunk in raw.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "=" in chunk and out:
            out[-1] += f",{chunk}"
        else:
            out.append(chunk)
    return out


def _note_ranking_disagreements(summary: dict, metric_names: list) -> None:
    """Say so when the pass rate and a metric order the candidates differently.

    Seen live on the code lane: one model passed 50% of cases to another's 33%
    while writing 52.8% correct code to the other's 75.6%. A case with six
    strict checks fails outright on a single miss, so the binary view punishes
    the better model. Both numbers are true and neither is the answer on its
    own, so the reader has to be told they point different ways rather than
    reading the top line as a verdict.
    """
    if len(summary) < 2:
        return
    by_rate = [n for n, _ in sorted(summary.items(),
                                    key=lambda kv: -kv[1]["pass_rate"])]
    for metric in metric_names:
        # A TIE on pass rate cannot disagree with anything. Three parakeets all
        # scored 40/40 and the note still announced that one "passes more
        # cases", which is not a disagreement, it is the note describing sort
        # order noise.
        rates = {s.get("pass_rate", 0) for s in summary.values()}
        if len(rates) < 2:
            continue

        # A metric computed over a DIFFERENT NUMBER OF CASES per candidate is
        # not a ranking, and this note was making exactly that comparison: on
        # its first live run it announced that local-mid scored better on ink,
        # from the one case it passed, against a rival scored over two.
        partial = {name for name, s in summary.items()
                   if s.get("metric_n", {}).get(metric, s["total"]) < s.get("judged", s["total"])}
        if partial:
            continue

        # Only candidates that actually reported this metric. A model that
        # failed every case has no opinion about it, and reading its absence as
        # a score is how a broken candidate wins.
        scored = {n: s for n, s in summary.items() if metric in s["metrics"]}
        if len(scored) < 2:
            continue
        by_metric = [n for n, _ in sorted(
            scored.items(), key=lambda kv: kv[1]["metrics"][metric],
            reverse=direction_of(metric) == "higher")]
        by_rate_scored = [n for n in by_rate if n in scored]
        if by_metric[0] != by_rate_scored[0]:
            print(f"\n  Note: pass rate and {metric} DISAGREE. {by_rate_scored[0]} "
                  f"passes more cases; {by_metric[0]} scores better on "
                  f"{metric}. A case fails outright on one missed check, so "
                  f"the pass rate punishes a strong model that slips once.")


def valid_only(results, validation: dict) -> dict:
    """candidate -> (passed, rows) over the cases whose verdict is valid. #920."""
    out: dict = {}
    for r in results:
        if validation.get(r.case_id) == "valid":
            passed, total = out.get(r.candidate, (0, 0))
            out[r.candidate] = (passed + bool(r.passed), total + 1)
    return out


def case_validation(modality: str, cases, results, machine: str) -> dict:
    """The repo lane's verdict per case for the receipt, with resolves counted over valid cases only. #920."""
    if modality != "repo":
        return {}
    from evals import repo
    got = repo.verdicts(cases, machine)
    rest = {k: v for k, v in sorted(got.items()) if v != "valid"}
    print(f"\nvalidation: {len(got) - len(rest)} of {len(got)} case(s) valid on this machine")
    for name, (passed, total) in sorted(valid_only(results, got).items()):
        print(f"  {name}: {passed}/{total} resolved over valid cases")
    for case_id, why in rest.items():
        print(f"  not counted {case_id}: {why}")
    return got


def report(summary: dict, resolved: dict | None = None) -> None:
    """Print the comparison, ordered by what actually distinguishes candidates.

    Pass rate first, then the quality metrics, then latency. Sorting on latency
    before quality is how a faster-but-worse candidate ends up on the top line.
    """
    metric_names = sorted({name for s in summary.values()
                           for name in s.get("metrics", {})})

    def rank(item):
        _, s = item
        # Negated for a higher-is-better metric so one ascending sort handles
        # both. Ranking every metric as an error rate put the candidate that
        # drew LEAST on the top line.
        scores = []
        for name in metric_names:
            # A NEUTRAL metric is reported and never ranked on. completion
            # tokens is the case: more is not better, and as higher-is-better
            # it would have put the most verbose candidate first.
            if direction_of(name) == "neutral":
                continue
            value = (s.get("metrics") or {}).get(name)
            if value is None:
                # A candidate that reported nothing must sort LAST, not as a
                # perfect score. Defaulting a lower-is-better metric to 0.0 put
                # a model that failed all 40 cases at the top of the ranking.
                scores.append(float("inf"))
            else:
                scores.append(value if direction_of(name) == "lower" else -value)
        return (-s.get("pass_rate", 0), scores, s.get("median_s", 0))

    arrows = {n: {"lower": "v", "higher": "^"}.get(direction_of(n), "-")
              for n in metric_names}
    header = (f"{'candidate':30} {'pass':>7} {'rate':>6} {'median':>8} "
              f"{'ttft':>8} {'first':>8} {'peak':>9}")
    for name in metric_names:
        header += f" {name + ' ' + arrows[name]:>9} {name + '.worst':>13}"
    # A wrong answer and a reply cut off at the budget are two findings. #628.
    header += f" {'wrong':>6} {'budget':>6}"
    print("\n" + "=" * len(header))
    print(header)

    for name, s in sorted(summary.items(), key=rank):
        # .get throughout: report() now also renders summaries READ FROM DISK
        # for --compare, and a run written by an older version will not have
        # every key this one expects. Degrading is right; a KeyError on a
        # historical result is not.
        peak_kb = s.get("peak_kb") or 0
        peak = f"{peak_kb / 1024 / 1024:.1f}GiB" if peak_kb else "-"
        ttft = s.get("ttft_median_s")
        ttft = f"{ttft:>7.2f}s" if ttft is not None else f"{'-':>8}"
        line = (f"{name:30} {s.get('passed', 0):>3}/{s.get('total', 0):<3} "
                f"{s.get('pass_rate', 0):>6.0%} "
                f"{s.get('median_s', 0):>7.2f}s {ttft} "
                f"{s.get('first_s', 0):>7.2f}s {peak:>9}")
        for metric in metric_names:
            value = (s.get("metrics") or {}).get(metric)
            worst = s.get("metrics_worst", {}).get(metric)
            line += (f" {value:>9.3f}" if value is not None else f" {'-':>9}")
            line += (f" {worst:>13.3f}" if worst is not None else f" {'-':>13}")
        line += f" {s.get('wrong', 0):>6} {s.get('budget', 0):>6}"
        print(line)

    named = {n: models.display(n, resolved) for n in summary if models.is_alias(n)}
    if named:
        print("\nmodels behind the aliases above:")
        for n, shown in named.items():
            print(f"  {n} = {shown}")

    agents = {n: (s2.get("agent") or {}).get("ctx") for n, s2 in summary.items()
              if "agent" in s2}
    if agents:
        print("\nserved context (tokens per slot; a long case past it fails on step 1):")
        for n, ctx in agents.items():
            print(f"  {n}: {ctx or 'unknown'}")

    rungs = {n: s2["by_rung"] for n, s2 in summary.items() if s2.get("by_rung")}
    if rungs:
        print("\npass by rung (passed / reached each budget, and the seconds spent there):")
        for n, got in rungs.items():
            print(f"  {n}: " + ", ".join(f"{m} {g['passed']}/{g['tried']} in {g['seconds']:.0f}s"
                                         for m, g in got.items()))

    cold = [n for n, s2 in summary.items() if s2.get("first_is_cold")]
    if cold:
        print(f"\n`first` is the FIRST case, not a warm number. For {cold[0]} it "
              f"is a cold start;\nfor the others the runtime was already up. A "
              f"one-shot caller meets `first`.")

    if metric_names:
        low = [n for n in metric_names if direction_of(n) == "lower"]
        high = [n for n in metric_names if direction_of(n) == "higher"]
        flat = [n for n in metric_names if direction_of(n) == "neutral"]
        legend = []
        if low:
            legend.append(f"{', '.join(low)}: lower is better (v)")
        if high:
            legend.append(f"{', '.join(high)}: higher is better (^)")
        if flat:
            legend.append(f"{', '.join(flat)}: reported, not ranked on (-)")
        print("  " + "; ".join(legend))

    # HOW they failed, not just how often. Qwen3-14B scored 7/9 on svg and
    # looked like a winner; both failures were null content from a thinking
    # model that spent the budget reasoning. The pass rate could not say so.
    for name, s in sorted(summary.items(), key=rank):
        kinds = [(k, s.get(k, 0)) for k in ("wrong", "empty", "errored", "budget")]
        shown = [f"{n} {k}" for k, n in kinds if n]
        if len(shown) > 0 and s.get("passed", 0) < s.get("total", 0):
            print(f"  {name}: {', '.join(shown)}")

    # Two candidates in ONE run can sit different exams: a case may be unfair to
    # a method (chart-bars asserts <text>, which tracing cannot emit) or to a
    # language. Their pass rates are then not comparable, and 4/4 against 2/6
    # reads exactly as though they were.
    sat = {name: set(s.get("case_ids", [])) for name, s in summary.items()}
    if len({frozenset(v) for v in sat.values()}) > 1:
        shared = set.intersection(*sat.values()) if sat else set()
        print("  Note: candidates sat DIFFERENT cases, so the pass rates are "
              "not directly comparable.")
        for name in sorted(sat):
            extra = sorted(sat[name] - shared)
            if extra:
                print(f"    {name}: also ran {', '.join(extra)}")
        print(f"    shared by all: {', '.join(sorted(shared)) or 'none'}")

    # A mean over two of nine cases is not comparable with a mean over nine.
    # local-mid's svg ink of 0.564 was exactly that, printed beside 0.229.
    for name, s in sorted(summary.items(), key=rank):
        asked = s.get("judged", s.get("total", 0))
        thin = {m: n for m, n in (s.get("metric_n") or {}).items()
                if m in metric_names and n < asked}
        if thin:
            parts = ", ".join(f"{m} over {n}/{asked}"
                              for m, n in sorted(thin.items()))
            print(f"  {name}: PARTIAL -- {parts}. Not comparable with a row "
                  f"scored over all {asked}.")

    for name, s in summary.items():
        for f in s.get("failures") or []:
            print(f"  {name}: {f}")

    _note_ranking_disagreements(summary, metric_names)

    # Only worth saying when nothing separates the candidates. With a quality
    # metric in hand the suite CAN rank them, and repeating the disclaimer
    # would train the reader to skip it.
    all_pass = [s for s in summary.values() if s["pass_rate"] == 1.0]
    distinct = len({tuple(sorted(s["metrics"].items()))
                    for s in summary.values()}) > 1
    if len(all_pass) > 1 and not distinct:
        print("\nNote: every candidate passed everything and no metric "
              "separates them. These checks are a competence gate, not a "
              "quality ranking.")


if __name__ == "__main__":
    raise SystemExit(main())
