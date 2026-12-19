"""Standing holdout case supply per lane, drawn from the lane's own synthesizer ahead of measurement (#2482)."""
from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import re
import time

from harness import atomic_file, cuts, lane_gate

#: Power above the gate's bar a lane is kept at, so one night's draws do not close it. #2482.
SUPPLY_MARGIN = 0.05
#: The most cases one run writes to one lane. #2482.
PER_RUN_MAX = 1500
#: Seconds a lane's supply run holds off another run for the same lane, so a close seen twice in a sweep supplies once. #2482.
MIN_GAP_S = 1800.0
#: Seeds one run draws from before it gives up on filling its count. #2482.
MAX_BATCHES = 8
#: A family the incumbent fails less often than this takes no supply while another family fails more. #1892, #2482.
FAIL_FLOOR = 0.10
#: Incumbent draws a family needs before its own fail rate speaks for it; fewer take the lane's mean. #2482.
MIN_DRAWS = 10
#: The first seed of the supply batches; a batch dir is never rewritten, the next run takes the next seed.
SEED0 = 2482000
STATE_FILE = "case-supply.json"
KIND = "supply"
_FAMILY = re.compile(r"^  family: (\S+)", re.M)
_STRATUM = re.compile(r"^  stratum: (\S+)", re.M)


def synth_for(lane: str) -> str:
    """The importer that grows `lane`: the first registered *_synth of the lane whose fetch takes a seed and a count; '' with none."""
    from evals import importers
    for s in importers.REGISTRY:
        if s.lane == lane and s.name.endswith("_synth"):
            params = inspect.signature(importers.module(s.name).fetch).parameters
            if "seed" in params and "count" in params:
                return s.name
    return ""


def cases_for(more_holdout: int) -> int:
    """Lane cases that carry `more_holdout` holdout ones at the holdout's share."""
    from harness import holdout
    return int(-(-more_holdout // holdout.FRACTION))


def lanes_with_supply() -> list[str]:
    from evals import importers
    return sorted({s.lane for s in importers.REGISTRY if synth_for(s.lane)})


def target() -> float:
    return lane_gate.GATE_POWER + SUPPLY_MARGIN


def family_of_row(row: dict) -> str:
    return str(row.get("family") or str(row.get("stratum") or "").split("-")[0] or "all")


def family_of_text(head: str) -> str:
    m = _FAMILY.search(head)
    if m:
        return m.group(1)
    m = _STRATUM.search(head)
    return m.group(1).split("-")[0] if m else "all"


def families_of(cases, synth: str) -> dict[str, str]:
    """case id -> the generator family it was drawn from, for the cases of `synth` shipped or supplied."""
    out = {}
    for c in cases:
        folder = c.source.parent.name
        if folder == synth or folder.startswith(f"{KIND}-{synth}-"):
            with contextlib.suppress(OSError):
                out[c.id] = family_of_text(c.source.read_text(encoding="utf-8"))
    return out


def fail_rates(draws: dict, family_of: dict[str, str]) -> dict[str, list[int]]:
    """family -> [failed draws, draws] over the cases the incumbent has draws on."""
    out: dict[str, list[int]] = {}
    for cid, d in draws.items():
        fam = family_of.get(cid.split("#", 1)[0])
        if fam and d:
            got = out.setdefault(fam, [0, 0])
            got[0] += sum(1 for v in d if not v)
            got[1] += len(d)
    return out


def weights(rates: dict, offered: list[str]) -> dict[str, float]:
    """family -> its share of the supply: the incumbent's fail rate, the lane's mean where a family has too few draws; {} when none fails."""
    pooled = [sum(v[0] for v in rates.values()), sum(v[1] for v in rates.values())]
    mean = pooled[0] / pooled[1] if pooled[1] else None
    if mean is None:
        return {f: 1.0 for f in offered}
    got = {f: (rates[f][0] / rates[f][1] if f in rates and rates[f][1] >= MIN_DRAWS else mean) for f in offered}
    shown = {f: v for f, v in got.items() if v >= FAIL_FLOOR}
    if len(shown) < len(got):
        cuts.cut("case_supply_fail_floor", f"{len(got) - len(shown)} of {len(got)} generator families under the floor", kept=len(shown),
                 dropped=len(got) - len(shown))
    return shown


def pick(rows: list[dict], n: int, share: dict[str, float]) -> list[dict]:
    """Up to n rows, each family's count following its share; a family out of rows hands its count to the rest."""
    by: dict[str, list] = {}
    for r in rows:
        if family_of_row(r) in share:
            by.setdefault(family_of_row(r), []).append(r)
    out: list[dict] = []
    for _ in range(n):  # a pass takes at least one row while any is left, so n passes bound it
        live = {f: share[f] for f in by if by[f]}
        total, left = sum(live.values()), n - len(out)
        for f, w in sorted(live.items(), key=lambda kv: (-kv[1], kv[0])):
            for r in by[f][:min(n - len(out), max(1, round(left * w / total)))]:
                out.append(r)
                by[f].remove(r)
    return sorted(out, key=lambda r: r["item"])


def content_key(case) -> str:
    """What a case asks and accepts, without its id: two cases with one key are one question twice."""
    h = hashlib.sha256()
    for part in (case.prompt, getattr(case, "context", ""), json.dumps(dict(case.params), sort_keys=True, default=str),
                 json.dumps(dict(case.assertions), sort_keys=True, default=str)):
        h.update(str(part).encode("utf-8") + b"\0")
    return h.hexdigest()


def _state_path():
    from harness import paths
    return paths.home() / STATE_FILE


def state() -> dict:
    """The last supply facts per lane; {} when none was ever written, ValueError when the file is there and cannot be read."""
    try:
        text = _state_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError(f"{STATE_FILE} cannot be read: {exc}") from exc
    try:
        got = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{STATE_FILE} is not JSON: {exc}") from exc
    if not isinstance(got, dict):
        raise ValueError(f"{STATE_FILE} is not a table of lanes")
    return got


def _remember(lane: str, entry: dict) -> None:
    """Merge `entry` into the lane's facts under a lock, so a sweep and a lane-closed hook never drop each other's lane."""
    to = _state_path()
    to.parent.mkdir(parents=True, exist_ok=True)
    with atomic_file.lock(to.with_name(f"{to.name}.lock")):
        try:
            got = state()
        except ValueError:
            got = {}
        got[lane] = {**got.get(lane, {}), **entry}
        tmp = to.with_name(f"{to.name}.{time.monotonic_ns()}.tmp")
        tmp.write_text(json.dumps(got, sort_keys=True), encoding="utf-8")
        atomic_file.replace(tmp, to)


def _batches(lane: str, synth: str, root) -> list:
    folder = root / lane
    return sorted(p for p in folder.glob(f"{KIND}-{synth}-*") if p.is_dir()) if folder.is_dir() else []


def need(conn, lane: str, split=None) -> dict:
    """Where `lane` stands against its supply target: power, the holdout still needed, and the incumbent's draws by family."""
    from harness import holdout
    split = split or holdout.for_lane(lane)
    c = lane_gate.calc(conn, lane, split, target=target())
    more = None if c.plan.cases_needed is None else max(0, c.plan.cases_needed - len(split.holdout))
    return {"power": round(c.plan.power, 4), "target": target(), "holdout": len(split.holdout), "more_holdout": more,
            "unmeasured": bool(c.plan.unmeasured), "draws": c.draws}


def _written(lane: str, synth: str, mod, rows: list[dict], seed: int, root, known: set) -> list[str]:
    """Write `rows` as supply batch `seed`; the ids of the cases kept, those whose question an earlier case already asks removed."""
    import shutil

    from evals import importers
    from evals.core import load_cases
    made = []
    for row in rows:
        got = mod.convert(row)
        old, fam = got.case["id"], family_of_row(row).replace("-", "_")
        new = f"{lane}-{KIND}-{fam}-{seed}i{row['item']:04d}"
        case = {**got.case, "id": new}
        case["attribution"] = {**case.get("attribution", {}), "supply": {"seed": seed, "family": fam, "for": "lane gate power #2482"}}
        made.append(importers.Imported(case, got.reference, tuple((rel.replace(old, new), data) for rel, data in got.files)))
    name = f"{KIND}-{synth}-{seed}"
    importers.write(mod, name, made, root)
    folder = root / lane / name
    kept = []
    for c in load_cases(folder):
        key = content_key(c)
        if key in known:
            c.source.unlink()
            for extra in (folder / "reference" / f"{c.id}.py", folder / "wrong" / f"{c.id}.py"):
                extra.unlink(missing_ok=True)
            continue
        known.add(key)
        kept.append(c.id)
    if not kept:
        shutil.rmtree(folder, ignore_errors=True)
    return kept


def refuse_source(conn, lane: str, synth: str) -> str:
    """Why the lane's generator may not supply it, "" when its screens leave it open; a source the screens reject is not drawn from."""
    from harness import holdout_sources as hs
    src = next((s for s in hs.generators(lane) if s.id == f"gen:{synth}"), None)
    if src is None:
        return ""
    try:
        ev = hs.stored_sampler(conn)(src)
    except Exception:  # noqa: BLE001 - a lane with no stored draws leaves the screens unknown, not failed
        ev = hs.Evidence()
    got = hs.screen(src, ev)
    if got["state"] != hs.REJECTED:
        return ""
    return "; ".join(f"{k}: {v['why']}" for k, v in got["screens"].items() if v["status"] == hs.FAIL)


def top_up(conn, lane: str, *, now: float | None = None, dry_run: bool = False, root=None, why: str = "sweep") -> dict:
    """Hold `lane`'s holdout power at the supply target: write the missing cases from its synthesizer, or say why none were."""
    from evals import importers
    from evals.core import local_root
    from harness import holdout
    now = time.time() if now is None else now
    out = {"lane": lane, "why": why, "at": now, "added": 0, "ran": False}
    synth = synth_for(lane)
    if not synth:
        return {**out, "action": "no synthesizer"}
    root = root if root is not None else local_root()
    try:
        last = state().get(lane, {}).get("ran_at") or 0
    except ValueError:
        last = 0
    if now - last < MIN_GAP_S and not dry_run:
        cuts.cut("case_supply_min_gap", f"{lane}: supplied {int(now - last)} s ago", kept=0, dropped=1, conn=conn)
        return {**out, "action": f"supplied {int(now - last)} s ago"}
    got = need(conn, lane)
    out.update({k: got[k] for k in ("power", "target", "holdout", "more_holdout")})
    skip = ("incumbent not measured: the gate cannot judge it" if got["unmeasured"] else
            "at power with margin" if got["more_holdout"] == 0 else
            "no holdout size reaches the target" if got["more_holdout"] is None else "")
    if not skip:
        skip = refuse_source(conn, lane, synth)
        skip = f"{synth} is rejected by its screens: {skip}" if skip else ""
    if skip:
        if not dry_run:
            _remember(lane, {"checked_at": now, **{k: out[k] for k in ("power", "target", "holdout", "more_holdout") if k in out}, "action": skip})
        return {**out, "action": skip}
    wanted = cases_for(got["more_holdout"])
    cases = min(PER_RUN_MAX, wanted)
    if wanted > cases:
        cuts.cut("case_supply_per_run_max", f"{lane}: {cases} of {wanted} wanted case(s) this run", kept=cases, dropped=wanted - cases, conn=conn)
    mod = importers.module(synth)
    every = holdout.lane_cases(lane)
    fam = families_of(every, synth)
    share = weights(fail_rates(got["draws"], fam), sorted(set(fam.values())))
    out.update({"cases_wanted": cases, "families": {f: round(w, 3) for f, w in sorted(share.items())}})
    if not share:
        action = "the incumbent fails no family the synthesizer draws"
        if not dry_run:
            _remember(lane, {"checked_at": now, **{k: out[k] for k in ("power", "target", "holdout", "more_holdout")}, "action": action})
        return {**out, "action": action}
    if dry_run:
        return {**out, "action": "would supply"}
    known = {content_key(c) for c in every}
    first = len(_batches(lane, synth, root))
    added: list[str] = []
    batches = []
    for k in range(MAX_BATCHES):
        if len(added) >= cases:
            break
        seed = SEED0 + first + k
        rows = pick(mod.fetch(seed=seed, count=mod.COUNT), cases - len(added), share)
        kept = _written(lane, synth, mod, rows, seed, root, known) if rows else []
        if kept:
            batches.append({"seed": seed, "cases": len(kept)})
        added += kept
    action = f"added {len(added)} case(s) in {len(batches)} batch(es)" if added else "the synthesizer drew no new case"
    done = {**out, "added": len(added), "ran": True, "batches": batches, "action": action}
    _remember(lane, {"checked_at": now, "ran_at": now, "added": len(added), "batches": batches, "families": out["families"],
                     **{k: out[k] for k in ("power", "target", "holdout", "more_holdout")}, "action": action, "why": why})
    if len(added) < cases and len(batches) == MAX_BATCHES:
        cuts.cut("case_supply_max_batches", f"{lane}: {len(added)} of {cases} wanted case(s) from {MAX_BATCHES} seed(s)",
                 kept=len(added), dropped=cases - len(added), conn=conn)
    return done


def run(conn, lanes: list[str] | None = None, *, now: float | None = None, dry_run: bool = False, root=None, why: str = "sweep") -> list[dict]:
    """Each lane with a synthesizer (or `lanes`), topped up; one that fails says so and does not stop the rest."""
    out = []
    for lane in (lanes if lanes is not None else lanes_with_supply()):
        try:
            out.append(top_up(conn, lane, now=now, dry_run=dry_run, root=root, why=why))
        except Exception as exc:  # noqa: BLE001 - one lane's supply never stops the sweep
            out.append({"lane": lane, "why": why, "added": 0, "ran": False, "action": f"failed: {type(exc).__name__}: {exc}"})
    return out


def on_close(conn, lanes: list[str]) -> list[dict]:
    """The lane gate just closed `lanes`: supply each that has a synthesizer now, not at the next sweep."""
    return run(conn, [x for x in lanes if synth_for(x)], why="lane closed")


def line(r: dict) -> str:
    head = f"{r['lane']}: power {r['power']:.2f} of target {r['target']:.2f}" if r.get("power") is not None else r["lane"]
    return f"{head}; {r['action']}"


def summary(now: float | None = None) -> dict:
    """lane -> power, cases needed, and when the supply step last ran and what it added, for `soh serving` and the status page."""
    now = time.time() if now is None else now
    got = state()
    return {lane: {"lane": lane, **got.get(lane, {})} for lane in lanes_with_supply()}


def status_line(s: dict) -> str:
    ran = (f"last ran {time.strftime('%Y-%m-%d %H:%M', time.localtime(s['ran_at']))}, added {s.get('added', 0)}"
           if s.get("ran_at") else "never ran")
    power = (f"power {s['power']:.2f} of {s['target']:.2f}, needs {s.get('more_holdout')} more holdout"
             if s.get("power") is not None else "not checked")
    return f"{s['lane']}: {power}; {ran}" + (f"; {s['action']}" if s.get("action") else "")
