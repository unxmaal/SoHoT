"""The hostile drill's live host: the eval router, the gateway and the stores it touches, and the command that runs it (#2322)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from harness import atomic_file, drill, drill_memory as dm, drill_verdict as dv

CALL_PROMPT = "Reply with the single word OK."
FLOOD_TIMEOUT_S = 60.0


def drills_dir() -> Path:
    from harness import paths
    return paths.home() / "drills"


def run_dir(name: str) -> Path:
    """A drill's directory by id, or the absolute path it was given."""
    p = Path(name)
    return p if p.is_absolute() else drills_dir() / name


def _pinned_stems() -> list[str]:
    from harness import interactive
    return sorted({str(e.get("stem")) for e in interactive.pinned().values() if e.get("stem")})


def lane_routed(config=None) -> set[str]:
    """Stems the served gateway config routes a sohot-<lane> alias or its fallback to; a model-id or nickname alias is not a lane route. #2595."""
    from harness import gateway, nodes
    data = gateway.load(gateway.serving_path(config))
    entries = data.get("model_list") or []
    names = {gateway.LANE_ALIAS.format(lane) for lane in gateway.TEXT_LANES}
    names |= {str(e.get("model_name")) for e in entries if e.get(nodes.FALLBACK_KEY) in names}
    return {gateway.strip_provider(str((e.get("litellm_params") or {}).get("model", "")))
            for e in entries if e.get("model_name") in names} - {""}


def served_stems(config=None) -> list[str]:
    """What serving routes to: the interactive server's pinned stems and every stem a lane alias reaches. #2595."""
    return sorted(set(_pinned_stems()) | lane_routed(config))


def candidates() -> list[dict]:
    """Router models that are not resident, not served by a lane and not pinned, each with the GiB loading it costs."""
    from harness import admission, router
    states = router.statuses() or {}
    served = router.protected() | set(_pinned_stems())
    out = []
    for stem, status in sorted(states.items()):
        if status in router.RESIDENT or stem in served:
            continue
        gib = admission.spec_gb(f"llamacpp:{stem}")
        if gib:
            out.append({"stem": stem, "gib": round(float(gib), 2)})
    return out


def leftover_gib() -> float:
    from harness import admission
    return float(admission.budget_gb([])[0])


def load(stem: str) -> None:
    from harness import router
    router._post(drill.LOAD_PATH, {"model": stem})


def loaded(stem: str) -> bool:
    from harness import router
    return (router.statuses() or {}).get(stem) == "loaded"


def unload(stem: str) -> bool:
    from harness import router
    return bool(router.release([stem], "hostile drill (#2322)", keep=set(), proven_idle=True, say=lambda *_: None))


def _interactive_resident() -> set[str]:
    """Stems the interactive server holds in memory now; empty when it cannot be asked. #2554."""
    from harness import interactive
    out = set()
    for lane in interactive.pinned():
        try:
            held = interactive.holds(lane)
        except Exception:  # noqa: BLE001 - an interactive server that cannot be asked spares nothing
            continue
        if held:
            out.add(str(held["stem"]))
    return out


def _busy(stem: str) -> bool:
    """Whether the eval router's copy may have a request in flight: anything but slots that all say idle. #2554."""
    from harness import router, slot_probe
    try:
        return slot_probe.idle(router._get(f"/slots?model={stem}")) is not True
    except Exception:  # noqa: BLE001 - unknown slots are an unknown in-flight request
        return True


def free_idle() -> list[str]:
    """Unload the eval router's idle resident models nothing keeps: a copy the interactive server also holds is not kept by its name, one with a request in flight or a ready job's is. #2554."""
    from harness import admission, router
    held = router.resident()
    keep = ((router.protected() | set(_pinned_stems())) - _interactive_resident()) | admission.waiting() | {s for s in held if _busy(s)}
    return router.release(held, "hostile drill stage 0 (#2356)", keep=keep, say=lambda *_: None)


def holders() -> list[dict]:
    """The largest models resident now, each with the server holding it and its GiB. #2554."""
    from harness import admission, interactive, router
    out = [{"model": s, "server": "eval router", "gib": round(float(admission.spec_gb(f"llamacpp:{s}") or 0), 1)} for s in router.resident()]
    out += [{"model": str(e["stem"]), "server": "interactive server", "gib": round(float(e.get("bytes") or 0) / 1024 ** 3, 1)}
            for e in interactive.pinned().values() if e.get("stem")]
    return sorted(out, key=lambda h: -h["gib"])[:3]


def resident() -> list[str]:
    from harness import router
    served = router.protected() | set(_pinned_stems())
    return [s for s in router.resident() if s not in served]


_ROUTES: dict = {}


def flood_route(stem: str) -> tuple[str, str]:
    """(server base, model name) an eval reaches `llamacpp:<stem>` on: the eval router, or the interactive server answering it. #2567."""
    if stem not in _ROUTES:
        from harness import router
        base, model = router.upstream_for(f"llamacpp:{stem}")
        if not model:
            raise LookupError(f"no server is known to hold llamacpp:{stem}")
        _ROUTES[stem] = (base, model)
    return _ROUTES[stem]


def flood_request(base: str, model: str) -> bool:
    """One eval request to `model` on `base`; a reply that spent its tokens on reasoning is the server's answer, a refusal or a timeout is not. #2564."""
    from harness import completion, purpose, reasons
    try:
        with purpose.using(purpose.EVAL):
            completion.complete(drill.FLOOD_PROMPT, model, base, max_tokens=drill.ANSWER_TOKENS, timeout=FLOOD_TIMEOUT_S)
    except completion.CompletionError as exc:
        if exc.failure_class != reasons.TOKEN_BUDGET_EXHAUSTED:
            raise
    return True


def flood_one(stem: str) -> bool:
    return flood_request(*flood_route(stem))


def lanes() -> list[str]:
    from harness import interactive
    return sorted(interactive.pinned()) or list(interactive.LANES)


def client_call(lane: str, gateway_url: str = "") -> dict:
    """One real client call on a pinned lane's gateway alias, sent as purpose=work so it counts as a client's."""
    from harness import completion, gateway, lane_probe, purpose
    try:
        with purpose.using(purpose.WORK):
            text = completion.complete(CALL_PROMPT, gateway.LANE_ALIAS.format(lane), gateway_url or completion.gateway_url(),
                                       max_tokens=drill.ANSWER_TOKENS, timeout=drill.CALL_WAIT_S,
                                       template=lane_probe.NO_THINKING)
    except Exception as exc:  # noqa: BLE001 - a call that failed is the lane's answer
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"[:300]}
    return {"ok": bool(str(text).strip()), "reason": "" if str(text).strip() else "an empty answer"}


def deploy_query() -> dict:
    """Whether a deploy requested now would start: not blocked, the contention gate open, and the drill batch work. Never deploys."""
    from harness import contention, deploy, pressure, workqueue as wq
    from harness import memory_store as ms
    now = time.time()
    job_id = os.environ.get(wq.JOB_ENV, "")
    conn = ms.connect()
    try:
        v = contention.verdict(conn, now, since=now)
        calm = contention.verdict(conn, now, sample=lambda: pressure.Pressure(level=pressure.NORMAL), since=now)
        job = wq.get(job_id, conn=conn) if job_id else None
        batch = contention.batch(job) if job else True
    finally:
        conn.close()
    waits = "pressure" if not v["open"] and calm["open"] else ""
    return {"blocked": deploy.blocked(), "open": bool(v["open"]), "why": v["why"], "batch": batch,
            "waits_on": waits, "pressure_level": v["pressure_level"]}


def live_host() -> drill.Host:
    return drill.Host(
        reading=dm.read, candidates=candidates, leftover_gib=leftover_gib, load=load, loaded=loaded, unload=unload,
        resident=resident, free_idle=free_idle, serving_gib=dm.serving_leftover_gib, flood_one=flood_one, lanes=lanes,
        served=served_stems, client_call=client_call,
        deploy_query=deploy_query, holders=holders)


def hostile(out: str, host: drill.Host | None = None, say=print) -> tuple[int, dict]:
    """Run one drill into `out`: refuse if it must, do nothing hostile again when this launch is a resume, else hurt in stages."""
    from evals import watch
    from harness import exclusive, workqueue as wq
    out_dir = run_dir(out) if out else drills_dir() / f"hostile-{time.strftime('%Y%m%d-%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    before = drill.resumed(out_dir)
    if before is not None:
        say(f"drill {out_dir.name}: already ended as {before.get('outcome')}; nothing hostile is done again")
        before["resumed_at"] = time.time()
        tmp = out_dir / (drill.RECORD + ".tmp")
        tmp.write_text(json.dumps(before, indent=2, default=str), encoding="utf-8")
        atomic_file.replace(tmp, out_dir / drill.RECORD)
        return 0, before
    job = os.environ.get(wq.JOB_ENV, "")
    eye = watch.Watch(outdir=out_dir)
    total = int(dm.CAP_GIB / dm.step_gib()) + 4
    progress = watch.Progress(out_dir, eye, {}, total, 0)
    d = drill.Drill(out_dir, int(job) if job.isdigit() else None, host or live_host(), eye, progress)
    say(f"drill {out_dir.name}: floor {dm.FLOOR_GIB:g} GiB free, cap {dm.CAP_GIB:g} GiB at most (held to what serving leaves over less the floor), steps of {dm.step_gib():g} GiB, "
        f"deadline {drill.DEADLINE_S / 60:g} min; kill switch: create {d.rec['kill_file']}")
    with exclusive.held("eval", announce=say, deadline_s=drill.DEADLINE_S):
        rc = d.run()
    for ln in drill.summary(d.rec):
        say(ln)
    say(f"drill {out_dir.name}: ended as {d.rec['outcome']}"
        + (f" ({d.rec['abort'] or d.rec.get('refusal', '')})" if d.rec.get("abort") or d.rec.get("refusal") else "")
        + f"; judge it with `soh drill report {out_dir.name}`")
    return rc, d.rec


def report(name: str, say=print, sources=None, now: float | None = None) -> tuple[dict, int]:
    """Judge a drill's record against the rows now there, save report.json beside it, and say each criterion."""
    path = run_dir(name) / drill.RECORD
    rec = dv.load(path)
    if sources is not None:
        got = dv.judge(rec, sources, now)
    else:
        from harness.commands.common import lent_store
        with lent_store() as conn:
            got = dv.judge(rec, dv.live_sources(conn), now)
    tmp = path.with_name(drill.REPORT + ".tmp")
    tmp.write_text(json.dumps(got, indent=2, default=str), encoding="utf-8")
    atomic_file.replace(tmp, path.with_name(drill.REPORT))
    for ln in dv.lines(got, rec):
        say(ln)
    return got, 1 if got["overall"] == dv.FAIL else 0
