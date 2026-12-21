"""A text subtask handed to a lane's adopted local model. #475.

The MCP server calls this in-process rather than shelling out to `soh`, because
the caller wants the first-token time and the model that answered, which the
CLI does not print. It stays the same product by sharing the route: the lane
commands resolve their model through route() here too.
"""
from __future__ import annotations

import contextlib
import json
import os
import statistics
import sys
import time
import urllib.request

import httpx

from harness import completion, context, cuts, exclusive, gateway, interactive, purpose, reasons, serving

#: Lanes a delegated completion may name: the ones the gateway aliases as sohot-<lane>.
LANES = (*gateway.TEXT_LANES, "repo")
MAX_PROMPT_CHARS = 100_000
#: The max_tokens cap when the served context is unknown.
MAX_TOKENS = 8192
#: Characters per prompt token where the served tokenizer cannot be asked; CJK and base64 run lower. #692.
CHARS_PER_TOKEN = 3
TIMEOUT_S = 300.0
#: Seconds to ask a server what it holds; an answer that late leaves residency unknown.
RESIDENCY_TIMEOUT_S = 2.0


class Refused(ValueError):
    """A request this module will not send, said before anything is loaded."""


def lane_model(lane: str, chosen: str | None = None) -> str:
    """-m when given, else the lane's adopted model here, else its typed constant. #297."""
    from harness import adopt, models, winners
    spec = chosen or models.current(adopt.serving_default(lane, winners.typed().get(lane, "")))
    models.warn(spec)
    return spec


def route(lane: str, chosen: str | None = None, via: str = "") -> tuple[str, serving.Route]:
    """(spec, Route) for a text lane, as every lane command resolves it; a method routes as its base. #581."""
    from harness import methods
    spec = lane_model(lane, chosen)
    if methods.is_method(spec) and not methods.text_method(spec):
        raise Refused(f"the {lane} lane serves {spec}, which draws with an image engine "
                      f"rather than answering in text; run `soh svg` for it")
    # A lane the interactive server holds is answered there, never on the eval router. #1561.
    pinned = None if chosen or via or methods.is_method(spec) else interactive.route(lane) or interactive.route_spec(spec)
    if pinned:
        return pinned
    where = serving.route(methods.base_of(spec) or spec, via)
    if not (chosen or via):
        _unbound_note(lane, spec, where)
    return spec, where


_NOTED: set = set()


def _unbound_note(lane: str, spec: str, where: serving.Route) -> None:
    """One stderr line per process when a hand-set scratch home sends a lane to its default. #1867"""
    from harness import paths
    if _NOTED or not paths.unbound_scratch():
        return
    _NOTED.add(lane)
    print(f"delegate: {paths.ENV_VAR}={paths.home()} binds no machine home, so the {lane} lane fell back to "
          f"{spec} at {where.base}; run `soh --scratch-home DIR` to reach this machine's interactive server "
          f"and adopted models (#1867)", file=sys.stderr)


def generate(spec: str, where: serving.Route, lane: str, prompt: str,
             call, method=None, context: str = "") -> tuple[str, dict, list]:
    """(text, cost, replies): `spec` served over `where`, each call made by
    call(prompt, model=, gateway=, modality=, sampling=) -> Completion; `method` serves over `spec`'s base. #581."""
    from harness import methods
    replies: list = []

    def ask(text: str, modality: str, sampling: dict | None = None, context: str = "") -> str:
        got = call(text, model=where.model, gateway=where.base, modality=modality,
                   sampling={**(where.sampling or {}), **(sampling or {})} or None,
                   **({"context": context} if context else {}))
        replies.append(got)
        return got.text
    if method is None:
        text, cost = methods.run(spec, lane, prompt, ask)
        return text, cost, replies
    base = methods.base_of(spec) or spec
    parsed = methods.Parsed(method, (), base, method.compose(base))
    text, cost = method.serve(parsed, lane, prompt, ask, None, **({"context": context} if context else {}))
    return text, cost, replies


def check_lane(lane: str) -> str:
    lane = (lane or "").strip().lower()
    if lane not in LANES:
        raise Refused(f"lane {lane!r} is not a text lane; delegation serves "
                      f"{', '.join(LANES)}. image and video go on the work queue.")
    return lane


def _mine(record: dict) -> bool:
    """Whether the lock's holder is this process's own queued job. #1349."""
    from harness import workqueue as wq
    me = os.environ.get(wq.JOB_ENV, "").strip()
    return bool(me) and str(record.get("job") or "").strip() == me


def busy() -> str:
    """What other than this process's own job holds the machine lock, or "". Never waits."""
    if os.environ.get(exclusive.HELD_ENV) == "1":
        return ""
    try:
        record = exclusive.gpu_holder(as_is=True)
    except exclusive.Unread as exc:
        print(f"delegate: not known to be busy ({exc})", file=sys.stderr)
        return ""
    return "" if not record or _mine(record) else exclusive.describe(record)


def held_now(who: str = "delegate") -> str:
    """busy() for a call about to load a model: Refused, the reason named, when the store is down. #1648."""
    try:
        return busy()
    except exclusive.StoreDown as exc:
        raise Refused(str(exclusive.refuse(who, exc))) from exc


def _preflight(*texts: str, max_tokens: int = 1) -> None:
    size = sum(len(t or "") for t in texts)
    if size > MAX_PROMPT_CHARS:
        cuts.cut("harness/delegate.py:MAX_PROMPT_CHARS", f"a {size}-character prompt refused", kept=0, dropped=1)
        raise Refused(f"prompt is {size} characters, over the {MAX_PROMPT_CHARS} "
                      f"cap; pass less material or summarise it first")
    if int(max_tokens) < 1:
        cuts.cut("harness/delegate.py:_preflight(max_tokens)", "a max_tokens under the floor refused", kept=0, dropped=1)
        raise Refused(f"max_tokens must be at least 1, not {max_tokens}")


def prompt_tokens(*texts: str, count=None) -> int:
    """Tokens in the prompt by the served tokenizer `count`, else at CHARS_PER_TOKEN. #692."""
    chars = sum(len(t or "") for t in texts)
    estimate = -(-chars // CHARS_PER_TOKEN)
    if count is None:
        return estimate
    try:
        return sum(int(count(t)) for t in texts if t)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return estimate


def cap(ctx: int | None, *texts: str, count=None) -> int:
    """The largest max_tokens a request may ask for: the served context less the prompt. #590, #692."""
    if ctx is None:
        return MAX_TOKENS
    return max(0, ctx - prompt_tokens(*texts, count=count))


def counter(spec: str):
    """count(text) by the tokenizer the spec is served with, or None where the server has none. #692."""
    where = context._upstream(spec)
    return completion.token_counter(*where) if where else None


def _budget(spec: str, max_tokens: int, *texts: str, where=None) -> None:
    pinned = interactive.upstream(where)
    ctx = interactive.served_ctx(pinned[1]) if pinned else context.served_ctx(spec)
    counted = (completion.token_counter(*pinned) if pinned else counter(spec)) if ctx else None
    most = cap(ctx, *texts, count=counted)
    if int(max_tokens) > most:
        if counted is None:
            budget_knob = "delegate_chars_per_token" if ctx else "harness/delegate.py:MAX_TOKENS"
            cuts.cut(budget_knob, f"{spec}: a max_tokens over the request cap refused", kept=0, dropped=1)
        where = (f"the {ctx}-token context {spec} is served at, less the prompt"
                 if ctx else f"the cap while {spec}'s served context is unknown")
        raise Refused(f"max_tokens must be 1..{most} ({where}), not {max_tokens}")


def _call_label(spec: str, n: int, modality: str) -> str:
    """Which call of a method this is, e.g. "call 2 of plan:<model> (the answer)"; "" for a plain model."""
    from harness import methods
    try:
        parsed = methods.parse(spec)
    except ValueError:
        parsed = None
    if parsed is None:
        return ""
    steps = parsed.method.extra.get("steps")
    if parsed.method.name == "plan":
        what = "the answer" if modality else "the plan"
    elif steps:
        what = "the answer" if n >= len(steps) else f"the {steps[n - 1].name}"
    else:
        what = f"sample {n}"
    return f"call {n} of {spec} ({what})"


def template(lane: str, thinking: bool | None) -> dict | None:
    """The lane's chat-template kwargs, with enable_thinking set when the caller says. #590."""
    kwargs = dict(completion.TEMPLATE.get(lane) or {})
    if thinking is not None:
        kwargs["enable_thinking"] = bool(thinking)
    return kwargs or None


def admit(holder: str, resident: bool | None, level: int | None) -> tuple[bool, str]:
    """(ok, why): may a delegated call go now? Only a model load needs the lock; None is residency unknown. #588, #694."""
    from harness.pressure import NORMAL
    if not holder:
        return True, ""
    if resident is None:
        return False, (f"this machine is busy with {holder} and its server did not say in "
                       f"{RESIDENCY_TIMEOUT_S:g}s whether the model is loaded (residency unknown), "
                       f"and delegation does not wait: retry when it finishes")
    if not resident:
        return False, (f"this machine is busy with {holder}; answering would load the "
                       f"model under its lock, and delegation does not wait: retry "
                       f"when it finishes")
    if level is not None and level > NORMAL:
        return False, (f"this machine is busy with {holder} and memory pressure is "
                       f"level {level}; delegation does not wait: retry when it finishes")
    return True, f"the model is resident, so nothing loads beside {holder}"


def running_job(conn=None, job_id=None) -> str:
    """Queued job `job_id`, else the one running here, with how long earlier runs of it took, or ""."""
    from harness import workqueue as wq
    try:
        job = wq.get(job_id, conn) if job_id else wq.current(conn)
        if job is not None and job.get("state") != wq.RUNNING:
            job = None
        took = wq.durations(job["title"], conn) if job else []
        # Another machine's speed is a weaker estimate, so it says whose it is. #697.
        elsewhere = bool(job) and not took
        if elsewhere:
            took = wq.durations(job["title"], conn, anywhere=True)
    except Exception:  # noqa: BLE001
        return ""
    if job is None:
        return ""
    started = wq._epoch(job.get("started"))
    ran = max(0.0, time.time() - started) / 60 if started else 0.0
    head = f"job {job['id']} ({job['title']}), running {ran:.0f} min"
    if not took:
        return f"{head}, no earlier run to estimate from"
    typical = statistics.median(took) / 60
    left = typical - ran
    whose = " on other or unrecorded machines" if elsewhere else ""
    if left <= 0:
        return f"{head}, past the {typical:.0f} min earlier runs of it{whose} took"
    return f"{head}, about {left:.0f} min left by earlier runs of it{whose}"


def _get_json(url: str) -> dict:
    with cuts.timeout("harness/delegate.py:RESIDENCY_TIMEOUT_S", f"{url}: residency unknown"):
        with urllib.request.urlopen(url, timeout=RESIDENCY_TIMEOUT_S) as r:
            return json.loads(r.read() or b"{}")


def upstream(where: serving.Route, config=None) -> tuple[str, str]:
    """(server base, model name) that answers `where`, a gateway alias resolved; ("", "") if unknown."""
    from harness.completion import is_gateway
    base = serving.bare(where.base)
    if not is_gateway(base):
        return base, where.model
    served = gateway.serving_path(config)
    # A lane alias, its node route and @local twin exist only in the config the gateway was started with. #1653.
    for entries in (gateway.load(config), gateway.load(served) if served.exists() else {}):
        for entry in entries.get("model_list") or []:
            if str(entry.get("model_name", "")).strip().lower() == where.model.lower():
                params = entry.get("litellm_params") or {}
                return (str(params.get("api_base", "")).rstrip("/").removesuffix("/v1"),
                        gateway.strip_provider(str(params.get("model", ""))))
    return "", ""


def loaded(where: serving.Route, get=None, config=None) -> bool | None:
    """True when the server behind `where`, on any host, holds its model now; None when it did not answer. #694."""
    from harness import mlx_server
    get = get or _get_json
    base, model = upstream(where, config)
    if not model:
        return False
    try:
        engine = serving.engine_at(base, config=config)
        if engine == serving.LLAMACPP:
            for m in get(base + "/models").get("data") or []:
                status = m.get("status")
                value = status.get("value") if isinstance(status, dict) else status
                if m.get("id") == model and value == "loaded":
                    return True
            return False
        if engine == serving.DEFAULT:
            return get(base + mlx_server.LOADED_PATH).get("model") == model
        if engine in serving.VLLM_ENGINES:
            return any(m.get("id") == model
                       for m in get(base + "/v1/models").get("data") or [])
    except Exception:  # noqa: BLE001
        return None
    return False


def _gate(where: serving.Route) -> bool | None:
    """Refuse a call that would load a model while another job holds the machine lock; its residency, None unasked."""
    # The interactive server keeps its models whatever evals load, and the cloud loads none here. #1561, #2045.
    if interactive.upstream(where) or interactive.hosted(where):
        return True
    try:
        base, _ = upstream(where)
    except Exception:  # noqa: BLE001
        base = ""
    # This machine's lock and pressure say nothing about a server on another host.
    if base and not serving.loopback(base):
        return None
    held = held_now()
    if not held:
        return None
    holder = _holder(held)
    resident = loaded(where)
    level = None
    if resident:
        from harness import pressure
        level = pressure.sample().level
    ok, why = admit(holder, resident, level)
    if not ok:
        raise Refused(why)
    return resident


def _holder(held: str) -> str:
    """The lock's holder with its own queued job, never the queue's current one: that may be this caller. #1349."""
    owner = str(exclusive.machine_holder().get("job") or "").strip()
    job = running_job(job_id=owner) if owner else ""
    return f"{held} under {job}" if job else held


def _turn(where: serving.Route, lane: str = "", clock=time.monotonic, sleep=time.sleep) -> dict:
    """{resident, waited, holder, beside, cut}: go now when nothing is held or the model is resident, beside any case in
    flight (both timings record it); else wait for a running eval to yield between cases. Its case is cut, a harness
    cut it runs again, once the wait reaches CUT_AFTER_S or the case is CUT_FACTOR past its plan; CUT_WAIT_S on, refuse,
    unless the case ignored the cut and its planned end is inside WAIT_S or past, when the wait runs to the boundary. #2407, #2413.
    The serving probe's call cuts as a client's does, so it sees what a client gets. #1556, #2352, #2396."""
    from harness import serve_lease
    started = clock()
    held = held_now()
    if not held:
        return {"resident": None, "waited": 0.0, "holder": "", "beside": "", "cut": False}
    holder = _holder(held)
    resident = loaded(where)
    level = None
    if resident:
        from harness import pressure
        level = pressure.sample().level
    if admit(holder, resident, level)[0]:
        found = serve_lease.yielders()
        beside = serve_lease.in_flight(found) if serve_lease.mark_beside(found, lane) else ""
        return {"resident": resident, "waited": 0.0, "holder": holder, "beside": beside, "cut": False}
    cut_at = None
    holds = False
    while True:
        found = serve_lease.yielders()
        waited = clock() - started
        if not held_now() or serve_lease.yielded(found):
            # A yielded eval sits between cases and keeps its model; loading the lane's model runs beside no case.
            return {"resident": False if found else resident, "waited": waited, "holder": holder,
                    "beside": "", "cut": cut_at is not None}
        case = serve_lease.in_flight(found)
        past = serve_lease.past_plan(found)
        if cut_at is None and case and serve_lease.cuttable(found) and (waited >= serve_lease.CUT_AFTER_S or past):
            cuts.cut("serve_lease_cut_factor" if past else "serve_lease_cut_after",
                     f"a case cut to serve a delegation behind {held}", kept=0, dropped=1)
            serve_lease.ask_cut(found, f"a {lane} delegation waited {waited:.0f}s"
                                + (", the case past its plan" if past else ""))
            cut_at = waited
        limit = serve_lease.WAIT_S if cut_at is None else cut_at + serve_lease.CUT_WAIT_S
        if cut_at is not None and not holds and waited >= limit:
            left = serve_lease.plan_left(found)
            owed = None if left is None else max(left, 0.0)
            fits = owed is not None and waited + owed <= serve_lease.WAIT_S
            holds = fits and waited + owed + serve_lease.PLAN_SLACK_S <= serve_lease.WAIT_S
            if fits and not holds:
                cuts.cut("serve_lease_plan_slack", f"a delegation refused behind {held}", kept=0, dropped=1)
        if holds:
            limit = serve_lease.WAIT_S
        if waited >= limit:
            cuts.cut("serve_lease_cut_wait" if cut_at is not None else "serve_lease_wait",
                     f"a delegation refused behind {held}", kept=0, dropped=1)
            serve_lease.record_wait(lane, holder, waited, serve_lease.REFUSED, case, cut=cut_at is not None)
            why = (f"{case}; it was asked to cut that case and did not within {serve_lease.CUT_WAIT_S:g}s"
                   if cut_at is not None and not holds else
                   f"{case}; it ignored a cut and did not end in {serve_lease.WAIT_S:g}s" if holds else
                   f"it does not yield to serving and did not finish in {serve_lease.WAIT_S:g}s" if not found else
                   f"it did not reach a case boundary in {serve_lease.WAIT_S:g}s")
            raise Refused(f"this machine is busy with {holder}; {why}, and answering would load the model "
                          f"under it: retry when it yields or finishes")
        sleep(serve_lease.POLL_S)


@contextlib.contextmanager
def _serving(where: serving.Route, lane: str, max_tokens: int, timeout: float | None, serves: bool,
             probes: bool = False):
    """{timeout, waited, beside, ...}: work for a caller holds the serving lease from its wait through its grace;
    a program's call gates as before, but the serving probe's, with a batch holding the machine, waits and cuts the
    case as a client's does, so it reports what a client gets. #2396. Its call_id, set by the caller, joins the serve_waits row to the delegation. #1556."""
    from harness import serve_lease
    try:
        base, _ = upstream(where)
    except Exception:  # noqa: BLE001
        base = ""
    node = interactive.node_of(where) if serves else ""
    if node:
        # Interactive work on a node never waits: its lease makes the node's batch yield between cases. #1689.
        lease = serve_lease.Lease(lane, f"a {lane} delegation", node=node)
        lease.serving()
        try:
            yield {"timeout": _allowance(where, max_tokens, timeout), "waited": 0.0, "beside": ""}
        finally:
            lease.idle()
        return
    # A server on another host is not this machine's to preempt; the interactive server's models are never evicted.
    elsewhere = (base and not serving.loopback(base)) or interactive.upstream(where) or interactive.hosted(where)
    if elsewhere or not (serves or (probes and held_now())):
        yield {"timeout": _allowance(where, max_tokens, timeout), "waited": 0.0, "beside": ""}
        return
    lease = serve_lease.Lease(lane, f"a {lane} delegation")
    try:
        turn = _turn(where, lane)
    except Refused:
        lease.drop()
        raise
    lease.serving()
    resident = turn["resident"]
    turn["timeout"] = timeout or _timeout(max_tokens, loaded(where) if resident is None else resident)
    try:
        yield turn
        if turn["holder"]:
            serve_lease.record_wait(lane, turn["holder"], turn["waited"],
                                    serve_lease.BESIDE if turn["beside"] else serve_lease.ANSWERED,
                                    turn["beside"], call_id=turn.get("call_id", ""), cut=turn["cut"])
    finally:
        lease.idle()


def _timeout(max_tokens: int, resident: bool | None) -> float:
    """Long enough for the reply budget at the slowest decode, plus a load when the model may not be held. #694."""
    load = 0.0 if resident else completion.LOAD_TIMEOUT_S
    return max(TIMEOUT_S, completion.timeout_for(int(max_tokens or 0))) + load


def _allowance(where: serving.Route, max_tokens: int, timeout: float | None) -> float:
    """Gate the call, then `timeout` or one sized by the model's residency, asked even when no lock is held."""
    resident = _gate(where)
    return timeout or _timeout(max_tokens, loaded(where) if resident is None else resident)


def _timing(got: completion.Completion, started: float, replies=()) -> dict:
    """Timing of `got`; token counts summed over every reply a method made."""
    replies = list(replies) or [got]

    def total(key):
        counts = [(r.usage or {}).get(key) for r in replies]
        return sum(counts) if all(c is not None for c in counts) else counts[-1]
    waited = completion.busy_s(started)
    return {"ttft_s": (replies[0].timing or {}).get("ttft_s"),
            "seconds": round(completion.since(started), 4),
            "prompt_tokens": total("prompt_tokens"),
            "completion_tokens": total("completion_tokens"),
            **({"busy_wait_s": round(waited, 3)} if waited else {})}


@contextlib.contextmanager
def as_work(lane: str, spec: str, where: serving.Route, stream: bool, delegation: bool = False,
            tag: str = ""):
    """Send the block's requests tagged `tag` (work, or smoke inside a serving probe's call); one that skips the gateway is logged as the gateway would. #825.

    `delegation` also records the result as a delegations row sharing the request row's call_id. #829.
    """
    direct = not completion.is_gateway(where.base)
    tag = tag or marked()
    from harness import delegations, usage
    # A delegation's request row goes where its delegations row goes, the live store included. #1717.
    write = delegations.request if delegation or delegations.behalf() else usage.record
    got: dict = {}
    at = time.time()
    with purpose.using(tag):
        try:
            yield got
        except Exception as exc:
            if direct:
                write(usage.direct_row(lane, spec, where.model, at, error=exc, stream=stream, tag=tag))
            raise
    # One id for the delegation and its request rows: LiteLLM's via the gateway, else the delegation's own. #829, #1721.
    call_id = got.get("call_id") or delegations.behalf() or (delegations.new_id() if delegation else "")
    if direct:
        write({**usage.direct_row(lane, spec, got.get("model") or where.model, at, got,
                                  stream=stream, tag=tag), "call_id": call_id})
    if delegation:
        got.update(delegations.note(got, call_id, gateway=bool(got.get("call_id"))))


def marked() -> str:
    """work, or smoke when the serving probe marked this call, whose requests are not a client being served. #2322"""
    return purpose.SMOKE if purpose.current() == purpose.SMOKE else purpose.WORK


def tag_of(delegated: bool) -> str:
    """work for a delegation, smoke when the probe marked it; eval or smoke inside a process measuring the lane; else internal. #1701"""
    if delegated:
        return marked()
    return purpose.current() if purpose.current() in purpose.MEASURING else purpose.INTERNAL


_tag = tag_of


def complete(lane: str, prompt: str, system: str | None = None,
             max_tokens: int = 2048, temperature: float | None = None,
             timeout: float | None = None, thinking: bool | None = None, delegated: bool = False,
             model: str | None = None, tag: str | None = None,
             max_tokens_knob: str = "harness/delegate.py:complete(max_tokens)",
             method=None, context: str = "") -> dict:
    """The lane's adopted model or method, timed; `method` is a method's cost. Raises Refused or CompletionError.

    A `method` given is served over the lane's base though no registry holds it: a drafted template's canary. #1476.

    `thinking` None serves the lane as it was measured; False sends enable_thinking false.
    Only `delegated` (an agent's local_complete) is work with a delegations row; a program's call is internal. #1158.
    """
    lane = check_lane(lane)
    if not (prompt or "").strip():
        raise Refused("empty prompt")
    _preflight(prompt, system or "", max_tokens=max_tokens)
    spec, where = route(lane, model)
    if delegated:
        from harness import delegations
        shaped_out = delegations.shape_refusal(lane, spec)
        if shaped_out:
            raise Refused(shaped_out)
    from harness import methods
    base = methods.base_of(spec) or spec
    _budget(base, max_tokens, prompt, system or completion.SYSTEM.get(lane, ""), where=where)
    floored = timeout is None and TIMEOUT_S >= completion.timeout_for(int(max_tokens or 0))
    kind = tag or _tag(delegated)
    with _serving(where, lane, max_tokens, timeout, kind == purpose.WORK,
                  bool(delegated) and kind == purpose.SMOKE) as turn:
        timeout = turn["timeout"]
        started = time.perf_counter()
        made = []

        def call(text, modality="", **kw):
            made.append(modality)
            mine = system if modality else None
            label = _call_label(spec, len(made), modality)
            try:
                # Each call of a method gets the whole cap and the thinking switch. #581.
                if label:
                    _budget(base, max_tokens, text, mine or completion.SYSTEM.get(modality, ""), where=where)
                if modality == "claims":
                    from harness.checks import claims
                    try:
                        kw = {**kw, "response_format": claims.response_format(claims.served_schema())}
                    except claims.NoSchema as exc:
                        raise Refused(str(exc)) from exc
                return completion.complete_full(
                    text, modality=modality, timeout=timeout,
                    temperature=temperature, max_tokens=int(max_tokens), stream=True,
                    system=mine, template=template(modality, thinking), **kw)
            except Refused as exc:
                raise Refused(f"{label}: {exc}") from exc
            except completion.CompletionError as exc:
                if exc.failure_class == reasons.TIMEOUT and floored:
                    cuts.cut("harness/delegate.py:TIMEOUT_S", f"{spec}: no reply in time", kept=0, dropped=1)
                if exc.failure_class != reasons.TOKEN_BUDGET_EXHAUSTED:
                    raise
                cuts.cut(max_tokens_knob, f"{spec}: reply cut at its token budget", value=max_tokens)
                hint = "" if thinking is False else " Or pass thinking=false to answer without reasoning."
                raise completion.CompletionError(
                    f"{label + ': ' if label else ''}{exc}{hint}",
                    exc.failure_class, exc.limit) from exc
        with (as_work(lane, spec, where, stream=True, delegation=delegated, tag=tag or _tag(delegated)) as out,
              completion.measuring()):
            text, cost, replies = generate(spec, where, lane, prompt, call, method=method, context=context)
            got = replies[-1]
            out.update({"text": text, "lane": lane, "spec": spec,
                        "model": _answered_by(got.model or where.model), "method": cost or None,
                        "call_id": got.call_id, **_timing(got, started, replies), **_waited(turn),
                        **_fell_back(lane, spec, model)})
        turn["call_id"] = out.get("call_id", "")
    return out


def _fell_back(lane: str, spec: str, chosen: str | None) -> dict:
    """{"fallback": why} when the lane answered with other than its adopted model for a reason on record. #2334."""
    from harness import lane_served
    why = "" if chosen else lane_served.fallback(lane, spec)
    return {"fallback": why} if why else {}


def _waited(turn: dict) -> dict:
    """The seconds a delegation waited for a running eval, and the case it answered beside, when either. #1556."""
    return {**({"serve_wait_s": round(turn["waited"], 3)} if turn["waited"] else {}),
            **({"co_tenant": turn["beside"]} if turn["beside"] else {})}


def _answered_by(model: str) -> str:
    """The real id behind a model name a server echoed; the name when nothing resolves it. #670."""
    from harness import models
    return models.resolve(model) or model


def check_schema(schema) -> dict:
    """The flat decide schema, validated as `soh decide` validates it."""
    from harness.checks import decide as decide_check
    if not isinstance(schema, dict) or not schema:
        raise ValueError("the schema must map field names to fields")
    for name, spec in schema.items():
        if not isinstance(spec, dict):
            raise ValueError(f"field {name!r} must be an object")
        decide_check.choices(spec)
        if not str(spec.get("description") or "").strip():
            raise ValueError(f"field {name!r} needs a description")
    return schema


def ask(question: str, schema: dict, where: serving.Route, context: str = "",
        timeout: float | None = None, stream: bool = False):
    """(answers/probabilities body, Completion): the core of `soh decide`. #423."""
    from harness.checks import decide as decide_check
    prompt = f"{question.rstrip()}\n\n{decide_check.render(schema)}"
    got = completion.complete_full(
        prompt, model=where.model, gateway=where.base, modality="decide",
        context=context, timeout=timeout or completion.TIMEOUT_S,
        sampling=where.sampling or None, top_logprobs=completion.TOP_LOGPROBS,
        stream=stream, response_format=decide_check.response_format(schema))
    parsed = decide_check.parse(
        decide_check.from_logprobs(got.text, got.tokens, schema), schema)
    missing = [n for n, f in parsed.items() if f["answer"] is None]
    if missing:
        raise ValueError(f"no usable answer for {', '.join(missing)}: "
                         f"{got.text.strip()[:200]}")
    body = {"answers": {n: f["answer"] for n, f in parsed.items()},
            "probabilities": {n: f["probs"] or {f["answer"]: 1.0}
                              for n, f in parsed.items()}}
    return body, got


def decide(question: str, schema: dict, context: str = "",
           timeout: float | None = None, delegated: bool = False) -> dict:
    """`soh decide` on the decide lane's adopted model, timed; `delegated` as in complete()."""
    if not (question or "").strip():
        raise Refused("empty question")
    check_schema(schema)
    _preflight(question, context, str(schema))
    spec, where = route("decide")
    kind = _tag(delegated)
    with _serving(where, "decide", 0, timeout, kind == purpose.WORK, bool(delegated) and kind == purpose.SMOKE) as turn:
        timeout = turn["timeout"]
        started = time.perf_counter()
        # Whole, not streamed: the gateway drops logprobs from a stream, and they are the answer.
        with (as_work("decide", spec, where, stream=False, delegation=delegated, tag=_tag(delegated)) as out,
              completion.measuring()):
            body, got = ask(question, schema, where, context=context, timeout=timeout)
            out.update({**body, "lane": "decide", "spec": spec,
                        "model": got.model or where.model, "call_id": got.call_id,
                        **_timing(got, started), **_waited(turn)})
        turn["call_id"] = out.get("call_id", "")
    return out
