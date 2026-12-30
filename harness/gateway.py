"""Where the gateway config is, asked once.

Five modules resolved this independently -- coverage, discover, rank, and
screen twice -- with the same expression copied five times:

    Path(os.environ.get("GATEWAY_CONFIG", <repo> / "gateway" / "config.yaml"))

That is the "one question, two answers" class, and the fifth copy was added
while fixing a different instance of it. The copies agree today; nothing made
them, and a sixth would agree only by the author remembering.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path

ENV_VAR = "GATEWAY_CONFIG"

#: The repo root, two parents up from this file.
REPO = Path(__file__).resolve().parent.parent

DEFAULT = REPO / "gateway" / "config.yaml"

#: LiteLLM prefixes a provider onto the upstream model id. Stripping is how an
#: alias resolves to the repo id mlx_lm.server can hot-swap to, so an
#: UNRECOGNISED prefix silently yields a model name nothing can serve. The
#: tracked configs are asserted against this list, so adding a provider to one
#: without adding it here fails rather than producing a wrong id.
PROVIDER_PREFIXES = ("openai/", "hosted_vllm/", "ollama/", "anthropic/")
#: Providers LiteLLM sends to their own hosted endpoint when an entry names no api_base. #1135.
HOSTED_PROVIDERS = ("anthropic/",)


def config_path(config=None) -> Path:
    """The gateway config this machine uses."""
    return Path(config or os.environ.get(ENV_VAR) or DEFAULT)


def load(config=None, share: bool = False) -> dict:
    """The config's parsed contents, or {} when it cannot be read.

    Fails OPEN by design: a missing or malformed config means "this machine
    serves nothing through a gateway", which is true of a fresh clone, and
    raising here would take down every tier that asks what is served.
    `share` hands back the cached parse itself, for a caller that only reads. #2191.
    """
    try:
        import yaml
    except ImportError:      # pragma: no cover - yaml is a hard dependency
        return {}
    try:
        text = config_path(config).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {}
    if text not in _PARSED:
        if len(_PARSED) >= 64:
            _PARSED.clear()
        _PARSED[text] = yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}
    return _PARSED[text] if share else copy.deepcopy(_PARSED[text])


#: Parsed configs keyed by their text: callers resolve aliases hundreds of times per command. #720.
_PARSED: dict[str, dict] = {}


def strip_provider(model: str) -> str:
    """The upstream id without LiteLLM's provider prefix."""
    got = (model or "").strip()
    for prefix in PROVIDER_PREFIXES:
        if got.startswith(prefix):
            return got[len(prefix):]
    return got


def hosted(entry: dict) -> bool:
    """Whether a config entry is answered by a hosted provider, not a server on this machine or a node. #1135."""
    from harness import nodes
    params = entry.get("litellm_params") or {}
    return (str(params.get("model") or "").startswith(HOSTED_PROVIDERS)
            and not params.get("api_base") and not entry.get(nodes.NODE_KEY))


#: Text lanes the served config names by lane, so a LAN client can ask for `sohot-code`. #297.
TEXT_LANES = ("code", "web", "svg", "extract", "decide", "agent", "claims")
LANE_ALIAS = "sohot-{}"
#: Text lanes whose requests carry response_format json_schema, so only llama-server can serve them. #572.
SCHEMA_LANES = ("decide", "claims")


def refresh_gateway() -> None:
    """Re-point the lane aliases to a new adoption once no request is in flight. #297, #483."""
    from harness import gateway_switch
    gateway_switch.spawn()


def served_path(config=None) -> Path:
    """Where the generated config goes: beside its base, so LiteLLM still finds schema_guard."""
    base = config_path(config)
    return base.with_name(f"{base.stem}.served{base.suffix}")


def serving_path(config=None) -> Path:
    """The served config the running gateway reads: a checkout on the live home without its own reads the deploy's. #1792."""
    own = served_path(config)
    if config is not None or os.environ.get(ENV_VAR) or own.exists():
        return own
    from harness import paths
    if not paths.is_live(paths.home() / "discovery.db"):
        return own
    deploy = paths.runs_elsewhere()
    return served_path(deploy / "gateway" / "config.yaml") if deploy is not None else own


def served(config=None, defaults=None, nodes=None) -> dict:
    """The base config plus a sohot-<lane> alias per text lane's adopted model, and an
    alias by name for an adopted model the base config does not list (#297); a serving
    node's models go to the node first (#684)."""
    from harness import serving
    from harness.completion import is_gateway
    data = load(config)
    entries = list(data.get("model_list") or [])
    by_name = {str(e.get("model_name", "")).strip().lower(): e for e in entries}
    if defaults is None:
        from harness import adopt
        defaults = adopt.lane_defaults()
    added = []
    from harness import interactive, methods
    held = interactive.pinned()
    from harness import lanes as _lanes
    for lane in TEXT_LANES:
        # A pinned lane is answered by the interactive server, which evals never load into; so is a lane that serves a pinned lane's model. #1561, #2597.
        pin = held.get(lane) or held.get(_lanes.follows(lane))
        if pin:
            added.append({"model_name": LANE_ALIAS.format(lane), serving.ENGINE_KEY: serving.LLAMACPP,
                          "litellm_params": interactive.params(pin)})
            continue
        spec = defaults.get(lane) or ""
        try:
            # A LiteLLM alias cannot run a method, so an adopted method's alias serves its base. #581.
            where = serving.route(methods.base_of(spec) or spec, config=config)
        except ValueError:
            continue
        known = by_name.get(where.model.lower())
        if is_gateway(where.base):
            if known is None:
                continue
            params = dict(known.get("litellm_params") or {})
        else:
            params = {"model": f"openai/{where.model}",
                      "api_base": f"{where.base}/v1", "api_key": "not-needed"}
            if known is None:
                by_name[where.model.lower()] = {"model_name": where.model,
                                                "litellm_params": params}
                added.append(by_name[where.model.lower()])
        added.append({"model_name": LANE_ALIAS.format(lane), "litellm_params": params})
    from harness import agent_models
    for m in agent_models.AGENT_MODELS:
        if m.name.lower() in by_name:
            continue
        try:
            added.append(agent_entry(m, _agent_params(m, config, held, by_name)))
        except ValueError:
            continue
    from harness import routes
    named = set(by_name) | {str(e["model_name"]).lower() for e in added}
    lanes_served = {lane: LANE_ALIAS.format(lane) for lane in TEXT_LANES if LANE_ALIAS.format(lane) in named}
    added.extend(routes.entries(lanes_served, named))
    from harness import nodes as _nodes
    if nodes is None:
        try:
            nodes = _nodes.load()
        except ValueError as exc:
            # A bad node list must not cost this machine its lane aliases; it serves everything itself.
            import sys
            print(f"warning: {exc}; serving without nodes", file=sys.stderr)
            nodes = []
    routed = _nodes.route({**data, "model_list": entries + added}, nodes)
    return {**routed, "model_list": [_capped(e, routed) for e in routed["model_list"]]}


def agent_entry(m, params: dict) -> dict:
    """One model_list entry for an agent model: its sampling at the top of litellm_params, its context in model_info."""
    entry = {"model_name": m.name, "litellm_params": {**params, **m.sampling},
             "model_info": {"max_input_tokens": m.ctx, "max_output_tokens": m.max_out, "sohot_agent": True}}
    if m.template:
        entry["litellm_params"]["extra_body"] = {"chat_template_kwargs": dict(m.template)}
    return entry


def _agent_params(m, config, held: dict, by_name: dict) -> dict:
    """Where an agent model is served, as litellm_params (A18); ValueError when its route is unknown."""
    from harness import interactive, serving
    stem = serving.router_stem(m.spec, config)
    pin = next((e for e in held.values() if e.get("stem") == stem), None) if m.spec.startswith(serving.LLAMACPP_PREFIX) else None
    if pin:
        return interactive.params(pin)
    where = serving.route(m.spec, config=config)
    if not m.spec.startswith(serving.LLAMACPP_PREFIX):
        known = by_name.get(where.model.lower())
        if known is not None:
            return dict(known.get("litellm_params") or {})
    return {"model": f"openai/{where.model}", "api_base": f"{where.base}/v1", "api_key": "not-needed"}


def lane_routes(config=None) -> list[tuple[str, str]]:
    """(stem, server base) for each sohot-<lane> alias and each fallback of one in the served config the gateway reads; a model-id or nickname alias is not a lane route. #2595."""
    from harness import nodes, serving
    entries = load(serving_path(config)).get("model_list") or []
    names = {LANE_ALIAS.format(lane) for lane in TEXT_LANES}
    names |= {str(e.get("model_name")) for e in entries if e.get(nodes.FALLBACK_KEY) in names}
    out = []
    for e in entries:
        if e.get("model_name") in names:
            params = e.get("litellm_params") or {}
            stem = strip_provider(str(params.get("model", "")))
            if stem:
                out.append((stem, serving.bare(str(params.get("api_base", "")))))
    return out


def lane_routed(config=None, off: str = "") -> set[str]:
    """The stems lane_routes names, less those on the server at `off`: with the serving-owned server there, what an eval home's server holds for serving. #2597."""
    from harness import serving
    return {stem for stem, base in lane_routes(config) if not off or base != serving.bare(off)}


def _capped(entry: dict, data=None) -> dict:
    """An mlx_lm.server deployment queues past its sized cap in LiteLLM; a declared cap is a ceiling. #542, #705."""
    from harness import node_state, nodes, serving
    params = dict(entry.get("litellm_params") or {})
    if entry.get(nodes.NODE_KEY):
        # A node's cap is what the node reports, never this machine's sizing; an MLX node that has not said gets 1. #754.
        cap = node_state.cap(str(entry[nodes.NODE_KEY]), strip_provider(str(params.get("model", ""))))
        if cap is None and entry.get(serving.ENGINE_KEY) == serving.DEFAULT:
            cap = 1
        return {**entry, "litellm_params": {**params, "max_parallel_requests": cap}} if cap else entry
    if serving.engine_at(str(params.get("api_base", "")), data=data or {}) != serving.DEFAULT:
        return entry
    cap = serving.mlx_parallel(strip_provider(str(params.get("model", ""))))
    if "max_parallel_requests" in params:
        cap = min(int(params["max_parallel_requests"]), cap)
    return {**entry, "litellm_params": {**params, "max_parallel_requests": cap}}


def write_served(config=None, defaults=None, nodes=None) -> Path:
    """Write served() beside the base config and return its path."""
    import yaml
    out = served_path(config)
    name = config_path(config).name
    out.write_text(f"# GENERATED by `python -m harness.gateway` from {name} and the "
                   f"adoptions table at serve time. Edit {name}, not this.\n"
                   + yaml.safe_dump(served(config, defaults, nodes), sort_keys=False),
                   encoding="utf-8")
    return out


if __name__ == "__main__":
    import sys
    print(write_served(sys.argv[1] if len(sys.argv) > 1 else None))
