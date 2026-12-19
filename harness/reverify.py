"""Re-run each wanted lane's served model when its runtime moves, when it ages, when real use regresses, or when its cases grow. #480, #486, #1535.

A served model is measured once, at adoption. This queues a normal job to run it
again, reads the run that job stores, and flags the lane when it failed or lost
to its last pass beyond the paired noise. It never changes what a lane serves.
"""
from __future__ import annotations

import dataclasses
import json
import re
import time
from collections import Counter

from harness import lanes as L

#: Seconds a re-run's job may wait pending before the reverification settles unrun and the job is cancelled. #1765.
PENDING_EXPIRY_S = 259200.0
#: Share of PENDING_EXPIRY_S after which a re-run's job outranks aged batch work, so the queue alone cannot expire it. #2457.
DUE_SHARE = 0.5

#: Days without a passing run before a served model is due again; per lane in meta.
DEFAULT_DAYS = 7.0
DAYS_KEY = "reverify_days:{}"
REQUESTED_BY = "reverify"
#: Below the default 0, so anything a person queued runs first.
PRIORITY = -10

VERSIONS, AGE, USAGE, CASES = "versions", "age", "usage", "cases"
#: The lane's incumbent is marked down (incumbent_down); a pass here clears the mark. #2168.
INCUMBENT = "incumbent"
PASSED, FAILED, REGRESSED, CANCELLED = "passed", "failed", "regressed", "cancelled"
#: The harness could not deliver the re-run: flagged, but never a verdict on the model. #408.
UNRUN = "unrun"
#: Passed on fewer shared cases than power.TARGET needs to see a loss of power.effect_for(lane); never a plain pass. #1504.
UNDERPOWERED = "underpowered"
FLAGGED = (FAILED, REGRESSED, UNRUN)
#: Re-runs queued for the same unchanged cases gap before the lane stops and Needs-you says so. #2242.
REPEAT_MAX = 3
ONLY_DIR = "reverify-only"

_TEXT_MLX = ("mlx", "mlx-lm", "litellm")
_TEXT_LLAMA = ("llama.cpp", "litellm")
_TEXT_VLLM = ("vllm-mlx", "vllm-metal", "vllm", "litellm")
_TEXT_DS4 = ("ds4", "litellm")
#: Runtimes each non-text lane runs through; text lanes ask serving.engine_for.
_LANE_RUNTIMES = {"video": ("diffusers", "torch"), "music": ("ace-step", "torch"),
                  "tts": ("mlx-audio", "mlx"), "stt": ("mlx-audio", "mlx")}
_MACOS = re.compile(r"macOS-(\d+(?:\.\d+)*)")


def days_for(conn, lane: str) -> float:
    got = conn.execute("SELECT value FROM meta WHERE key = ?",
                       (DAYS_KEY.format(L.canonical(lane)),)).fetchone()
    try:
        return float(got[0]) if got else DEFAULT_DAYS
    except (TypeError, ValueError):
        return DEFAULT_DAYS


def set_days(conn, lane: str, days: float) -> None:
    if float(days) <= 0:
        raise ValueError("the threshold is a number of days above 0")
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)",
                 (DAYS_KEY.format(L.canonical(lane)), str(float(days))))
    conn.commit()


def runtimes_for(lane: str, spec: str) -> tuple[str, ...]:
    """The version keys whose change can change what this lane's spec does."""
    lane = L.canonical(lane)
    if lane == "image":
        got = ("mflux", "mlx") if spec.startswith("mflux:") else ("diffusers", "torch")
    elif lane in _LANE_RUNTIMES:
        got = _LANE_RUNTIMES[lane]
    elif lane not in (*L.TEXT_SERVED, "decide"):
        from harness import machine
        got = (*machine.WATCHED, "llama.cpp")
    else:
        from harness import serving
        try:
            engine = serving.engine_for(spec)
        except serving.UnknownEngine:
            engine = None
        # An engine nothing names could be any of them, so every text runtime is watched.
        got = (tuple(dict.fromkeys((*_TEXT_MLX, *_TEXT_LLAMA, *_TEXT_VLLM, *_TEXT_DS4)))
               if engine is None else
               _TEXT_LLAMA if engine == serving.LLAMACPP else
               _TEXT_DS4 if engine == serving.DS4 else
               _TEXT_VLLM if engine in serving.VLLM_ENGINES else _TEXT_MLX)
    return (*got, "macos")


def _macos(text) -> str:
    m = _MACOS.search(str(text or ""))
    return m.group(1) if m else ""


def versions_now(facts: dict) -> dict:
    """This machine's runtime versions as machines.versions records them, plus macOS."""
    got = {k: str(v) for k, v in (facts.get("versions") or {}).items() if v}
    mac = _macos(facts.get("os"))
    if mac:
        got["macos"] = mac
    return got


def versions_of(run: dict) -> dict:
    """The versions a stored run's environment recorded."""
    try:
        env = json.loads(run.get("environment") or "{}")
    except ValueError:
        env = {}
    got = {k: str(v) for k, v in (env.get("versions") or {}).items() if v}
    mac = str(env.get("macos") or "") or _macos(env.get("os"))
    if mac:
        got["macos"] = mac
    return got


def bytes_moved(run: dict, spec: str, served=None) -> list[str]:
    """The runtime or model files whose bytes changed since a run recorded the spec's content identity. #1094."""
    from evals.run import text_candidate, text_spec
    from harness import identity
    try:
        env = json.loads(run.get("environment") or "{}")
    except ValueError:
        return []
    for ident in (env.get("identities") or {}).values():
        if (ident.get("parts") or {}).get("settings", {}).get("spec") != spec or not text_candidate(spec):
            continue
        now = (served or identity.served)(text_spec(spec))
        return identity.moved(ident, {"parts": {"served": now}})
    return []


def moved(before: dict, after: dict, keys) -> list[str]:
    """'pkg old -> new' per watched key both sides recorded and that differs."""
    return [f"{k} {before[k]} -> {after[k]}" for k in keys
            if before.get(k) and after.get(k) and before[k] != after[k]]


def _never_worked(conn, lane: str, spec: str, cid) -> bool:
    """The lane's own incumbent passed none of baseline.MIN_CASES or more stored cases, so it cannot beat what serves. #1497."""
    from harness import baseline, power
    draws, _ = power.served_profile(conn, lane, spec, cid=cid)
    return len(draws) >= baseline.MIN_CASES and not any(any(d) for d in draws.values())


def served(conn) -> dict[str, dict]:
    """lane -> what each wanted, unparked lane serves here, with any incumbent to re-run beside it."""
    from harness import adopt, candidates, report, winners
    typed = winners.typed()
    held = adopt.current(conn)
    out = {}
    for lane in L.WANTED:
        if L.is_closed(lane):
            continue
        row = held.get(lane) or {}
        spec = row.get("spec") or typed.get(lane, "")
        if not spec:
            continue
        cid = row.get("candidate_id") or report._candidate_of(conn, lane, spec)
        incumbent = ""
        if row.get("how") == adopt.MEASURED and row.get("incumbent_id"):
            inc = conn.execute("SELECT spec FROM candidates WHERE id = ?",
                               (row["incumbent_id"],)).fetchone()
            if (inc and inc["spec"] != spec and not adopt.is_reference(inc["spec"])
                    and not _never_worked(conn, lane, inc["spec"], row["incumbent_id"])):
                incumbent = inc["spec"]
        from harness import screen
        run_spec = row.get("spec") or screen.candidate_for(lane, spec) or spec
        out[lane] = {"lane": lane, "spec": run_spec, "candidate_id": cid,
                     "incumbent": incumbent,
                     "incumbent_id": (candidates.get(conn, incumbent) or {}).get("id")
                     if incumbent else None}
    return out


#: Re-runs never taken as a baseline; an unrun one that worked only could not be paired, so it is the next baseline. #1496.
_NO_BASELINE = (FAILED, REGRESSED)


def _flagged_runs(conn) -> set[int]:
    got = {r["run_id"] for r in conn.execute(
        "SELECT run_id FROM reverifications WHERE run_id IS NOT NULL AND outcome IN "
        f"({','.join('?' * len(_NO_BASELINE))})", _NO_BASELINE)}
    # A run of only the unmeasured cases holds too few to be a baseline. #2242.
    return got | {r["run_id"] for r in conn.execute(
        "SELECT v.run_id FROM reverifications v JOIN jobs j ON j.id = v.job_id "
        "WHERE v.run_id IS NOT NULL AND j.argv LIKE '%\"--only\"%'")}


def _metric(lane: str) -> str:
    """The per-row metric a lane ranks and pairs on; '' for pass bits, and for a lane paired per stratum. #733."""
    from harness import winners
    return "" if lane in winners.STRATIFIED else winners.PRIMARY.get(lane, "")


def _compared_on(lane: str) -> str:
    from harness import winners
    return _metric(lane) or ("pass bits at the stratum weights" if lane in winners.STRATIFIED else "")


def _working(rows: list[dict], lane: str) -> bool:
    """A case passed, or the lane's metric shows the model working where none passed, as the screen reads it. #733."""
    from harness import runs, screen
    return any(r["passed"] for r in rows) or bool(rows and screen.working(runs.summarize(rows), lane, "", ""))


def _scored(rows: list[dict], lane: str) -> str:
    """', <primary metric> <pooled value>' for a lane that ranks on one, else ''."""
    from harness import runs, winners
    name = winners.PRIMARY.get(lane, "")
    if not name or not rows:
        return ""
    got = (next(iter(runs.summarize(rows).values()), {}).get("metrics") or {}).get(name)
    return f", {name} {float(got):.3f}" if got is not None else ""


def baseline(conn, lane: str, cid, machines) -> dict | None:
    """The newest run here of the lane's own exam in which the served candidate worked (see _working) and that did not fail or regress."""
    from harness import holdout, runs
    if cid is None:
        return None
    skip = _flagged_runs(conn)
    exam = _exam_ids(lane)
    for run in runs.find(conn, lane=lane, tier=runs.MEASURE, machines=machines,
                         candidate_id=cid):
        if run["id"] in skip or run.get("generated_at") is None:
            continue
        got = runs.rows(conn, run["id"], cid)
        if exam and not exam & {holdout.base_id(r["case_id"]) for r in got}:
            continue
        if _working(got, lane):
            return run
    return None


def _exam_ids(lane: str) -> set[str]:
    """The base case ids of the lane's own exam; a run sharing none of them was another case set. #2459."""
    from harness import holdout
    return {holdout.base_id(c.id) for c in holdout.lane_cases(lane)}


def _same(cid) -> tuple[str, tuple]:
    return ("candidate_id IS NULL", ()) if cid is None else ("candidate_id = ?", (cid,))


def _latest(conn, lane: str, cid, settled: bool = False) -> dict | None:
    from harness import machine_scope
    same, args = _same(cid)
    done = " AND outcome != ''" if settled else ""
    # Another machine's re-run neither holds nor flags this machine's lane. #1929.
    here, mine = machine_scope.here(conn, "reverifications.mine")
    row = conn.execute(f"SELECT * FROM reverifications WHERE lane = ? AND {same}{done} AND {here} "
                       "ORDER BY id DESC LIMIT 1", (lane, *args, *mine)).fetchone()
    return dict(row) if row else None


def _usage_trigger(conn, lane: str, now: float) -> tuple[str, float] | None:
    """(warning, switched_at) when real use regressed after the lane's newest switch. #481."""
    from harness import usage
    try:
        comps = usage.around_switches(conn, lane=lane, now=now)
    except Exception:  # noqa: BLE001
        return None
    if not comps:
        return None
    warn = usage.regressions(comps[-1:])
    return (warn[0], comps[-1]["switch"]["switched_at"]) if warn else None


def lane_now(lane: str, spec: str, split: str) -> set[str]:
    """The case ids a re-run of `spec` at `split` would run today, as evals.run picks them."""
    from evals import run as er
    from harness import holdout
    return {c.id for c in er.cases_for(spec, holdout.only(holdout.lane_cases(lane), split or "all"))}


def _measured(conn, lane: str, cid, machines) -> set[str]:
    """Every base case the candidate has a measure row for in this lane here; a challenger's early stop is no gap. #1535."""
    from harness import holdout, runs
    clause, ids = runs._in("r.machine_id", machines)
    got = conn.execute("SELECT DISTINCT x.case_id FROM results x JOIN runs r ON r.id = x.run_id "
                       f"WHERE r.lane = ? AND r.tier = ? AND x.candidate_id = ?{clause}",
                       (lane, runs.MEASURE, cid, *ids)).fetchall()
    return {holdout.base_id(r[0]) for r in got}


def _unmeasured(conn, item: dict, base: dict, machines) -> tuple[list[str], int]:
    """The cases the served model was never measured on here, when its baseline shares some to pair on, and the split's size. #1535."""
    from harness import holdout, runs
    now = lane_now(item["lane"], item["spec"], base.get("split") or "all")
    if not now & {holdout.base_id(r["case_id"]) for r in runs.rows(conn, base["id"], item["candidate_id"])}:
        return [], len(now)
    return sorted(now - _measured(conn, item["lane"], item["candidate_id"], machines)), len(now)


def _cases_trigger(conn, item: dict, base: dict, machines) -> str:
    """Why the lane is due: cases the served model was never measured on here, when its baseline shares some to pair on; else ''. #1535."""
    new, total = _unmeasured(conn, item, base, machines)
    return f"{len(new)} of {total} {base.get('split') or 'all'} cases never measured here" if new else ""


def triggers(conn, item: dict, *, now: float, current: dict, machines) -> tuple[list, dict | None]:
    """[[kind, why], ...] for one lane, and the baseline run they were read against."""
    lane, cid = item["lane"], item["candidate_id"]
    base = baseline(conn, lane, cid, machines)
    out = []
    if base is not None:
        changed = moved(versions_of(base), current, runtimes_for(lane, item["spec"]))
        out += [[VERSIONS, why] for why in changed + bytes_moved(base, item["spec"])]
        grown = _cases_trigger(conn, item, base, machines)
        if grown:
            out.append([CASES, grown])
    days = days_for(conn, lane)
    if base is None:
        out.append([AGE, "no passing run on this machine"])
    else:
        age = (now - base["generated_at"]) / 86400.0
        if age > days:
            out.append([AGE, f"last passed {age:.0f} days ago"])
    use = _usage_trigger(conn, lane, now)
    if use is not None:
        last = _latest(conn, lane, cid)
        if not last or last["queued_at"] < use[1]:
            out.append([USAGE, use[0]])
    from harness import incumbent_down
    down = incumbent_down.marked(lane)
    if down:
        out.append([INCUMBENT, incumbent_down.why(down)])
    return out, base


def _committed_at() -> float | None:
    """The commit time of the checkout this code runs from, None when git cannot say."""
    from evals.environment import _sh
    from harness import paths
    got = _sh("git", "-C", str(paths.REPO), "log", "-1", "--format=%ct", "HEAD")
    return float(got) if got.isdigit() else None


def _harness_moved(conn, last: dict) -> bool:
    """An unrun re-run whose job stored no run, and the code here was committed or deployed after that job started. #1495, #1506."""
    if last["outcome"] != UNRUN or last["run_id"] is not None or last["job_id"] is None:
        return False
    job = conn.execute("SELECT started_at, reason FROM jobs WHERE id = ?", (last["job_id"],)).fetchone()
    from harness import job_state as js
    if job is not None and job["reason"] in (js.EXPIRED, js.NEVER_FITS):
        # It expired pending (#1765) or never fit (#1926): no code ran, so new code is no reason to queue it again before days_for.
        return False
    ran = (job["started_at"] if job else None) or last["queued_at"]
    from harness import deploy
    # A queue deploy's finish is when the code changed here; a commit can predate the job and deploy after it. #1506.
    code = max((t for t in (deploy.deployed_at(conn), _committed_at()) if t is not None), default=None)
    return code is not None and code > ran


def _reran_for_cases(last: dict | None, base_id) -> bool:
    """The baseline is the run of a re-run queued for new cases, so the ones it still lacks are cases it could not run. #1535."""
    if not last or base_id is None or last["run_id"] != base_id:
        return False
    return any(k == CASES for k, *_ in json.loads(last["triggers"] or "[]"))


def _never_here(conn, last: dict | None) -> str:
    """Why the last re-run's job, refused as never fitting, still could never be admitted here; '' when it now could. #2100."""
    from harness import admission
    from harness import job_state as js
    if not last or last["job_id"] is None:
        return ""
    job = conn.execute("SELECT reason, argv FROM jobs WHERE id = ?", (last["job_id"],)).fetchone()
    if job is None or job["reason"] != js.NEVER_FITS:
        return ""
    argv = json.loads(job["argv"]) if isinstance(job["argv"], str) else list(job["argv"] or [])
    return admission.never(admission.need({"argv": argv}, resident=lambda: []))


def _streak(conn, item: dict, found: list) -> int:
    """How many of the lane's newest re-runs, back to back, were queued for exactly these triggers. #2242."""
    from harness import machine_scope
    same, args = _same(item["candidate_id"])
    here, mine = machine_scope.here(conn, "reverifications.mine")
    got = conn.execute(f"SELECT triggers FROM reverifications WHERE lane = ? AND {same} AND {here} ORDER BY id DESC LIMIT ?",
                       (item["lane"], *args, *mine, REPEAT_MAX)).fetchall()
    n = 0
    for r in got:
        if json.loads(r["triggers"] or "[]") != found:
            break
        n += 1
    return n


def _stuck(conn, item: dict, found: list) -> bool:
    """Only the cases trigger has fired for this same gap on each of the lane's last REPEAT_MAX re-runs. #2242."""
    return bool(found) and all(k == CASES for k, _ in found) and _streak(conn, item, found) >= REPEAT_MAX


def stalled(conn) -> list[dict]:
    """The served lanes whose cases gap is the one their last REPEAT_MAX re-runs were queued for and did not close. #2242."""
    from harness import runs
    machines = runs.served_for(conn, runs.here(conn))
    out = []
    for lane, item in served(conn).items():
        base = baseline(conn, lane, item["candidate_id"], machines)
        why = _cases_trigger(conn, item, base, machines) if base is not None else ""
        if why and _stuck(conn, item, [[CASES, why]]):
            out.append({"lane": lane, "why": why, "times": REPEAT_MAX})
    return out


def _skip(conn, item: dict, found: list, now: float, base_id=None, force: bool = False) -> str:
    last = _latest(conn, item["lane"], item["candidate_id"])
    if last and not last["outcome"]:
        return f"already queued as job {last['job_id'] or '(gone)'}"
    if not found:
        return "nothing moved"
    if _stuck(conn, item, found):
        return (f"re-queued {REPEAT_MAX} times for the same gap ({found[0][1]}) and it did not close; "
                "stopped until the gap changes")
    never = _never_here(conn, last)
    if never:
        return f"its last re-run never fit and still would not: {never}"
    due = (last["settled_at"] or 0) + days_for(conn, item["lane"]) * 86400.0 if last else 0.0
    retry = force and any(k == INCUMBENT for k, _ in found)
    if last and last["outcome"] in FLAGGED and now < due and not retry and not _harness_moved(conn, last):
        return f"flagged {last['outcome']}: {last['detail']}; re-run again in {(due - now) / 86400.0:.1f} days"
    if all(k == CASES for k, _ in found) and _reran_for_cases(last, base_id):
        from harness import workqueue as wq
        return f"job {wq.label(last['job_id'])} already re-ran for new cases and its run {base_id} is the baseline"
    return ""


def argv(item: dict, base: dict | None = None) -> list[str]:
    """The evals.run command the job runs: the served spec, its incumbent when there is one, at the baseline's repeat and split."""
    from harness import screen
    specs = [item["spec"]] + ([item["incumbent"]] if item["incumbent"] else [])
    from harness import runner_gaps
    out = [*runner_gaps.launcher(specs, ["uv", "run", "python"], item["lane"]), "-m", "evals.run", "--modality", item["lane"],
           "--candidates", ",".join(specs)]
    route = screen.routed_gateway(item["spec"])
    if route:
        out += ["--gateway", route]
    from evals import repo_screen
    if item["lane"] == repo_screen.LANE:
        # The repo screen gates a new candidate's first full exam; what serves and its measured incumbent are past it. #1497.
        out.append("--unscreened")
    if base is not None:
        out += ["--repeat", str(int(base.get("repeat_count") or 1)),
                "--split", base.get("split") or "all"]
    return out


def plan(conn, *, now: float, facts: dict, lane: str = "", force: bool = False) -> list[dict]:
    """Every participating lane with its triggers and why it would not be queued."""
    from harness import runs
    want = L.canonical(lane)
    machines = runs.served_for(conn, runs.here(conn))
    current = versions_now(facts)
    out = []
    for name, item in served(conn).items():
        if want and name != want:
            continue
        found, base = triggers(conn, item, now=now, current=current, machines=machines)
        only = _unmeasured(conn, item, base, machines)[0] if base and found and all(k == CASES for k, _ in found) else []
        out.append({**item, "triggers": found, "only": only, "skip": _skip(conn, item, found, now, base["id"] if base else None, force),
                    "baseline_run_id": base["id"] if base else None,
                    "last_pass_days": None if base is None
                    else round((now - base["generated_at"]) / 86400.0, 1),
                    "days": days_for(conn, name), "argv": argv(item, base)})
    return out


def _write_only(entry: dict):
    """The --only file naming the cases a cases-triggered re-run runs. #2242."""
    from harness import incumbent_fill, paths
    path = paths.home() / ONLY_DIR / f"{entry['lane']}-{incumbent_fill.digest(entry['only'])}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entry["only"]), encoding="utf-8")
    return path


def _queue(conn, entry: dict, now: float, add) -> dict:
    from harness import candidates, memory_store as ms, paths
    if entry["candidate_id"] is None:
        # served() only looks up; the row a reverification names is created here. #1247.
        entry = {**entry, "candidate_id": candidates.ensure(conn, entry["spec"], lane=entry["lane"])}
    from harness import job_state as js
    argv_ = list(entry["argv"])
    if entry.get("only"):
        argv_ += ["--only", str(_write_only(entry))]

    def own(jobs):
        return conn.execute(
            "INSERT INTO reverifications (lane, candidate_id, spec, incumbent, triggers, "
            "job_id, baseline_run_id, machine_id, queued_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (entry["lane"], entry["candidate_id"], entry["spec"], entry["incumbent"],
             json.dumps(entry["triggers"]), int(jobs[0]["id"]), entry["baseline_run_id"],
             ms.machine_row(conn), now)).lastrowid
    _, [job] = js.add_owned(conn, [(argv_, {
        "title": f"reverify {entry['lane']}: {entry['spec']}", "cwd": str(paths.REPO),
        "priority": PRIORITY, "requested_by": REQUESTED_BY})], own, add)
    return {**entry, "job": job["id"]}


def _lost(before: list[dict], after: list[dict], metric: str = "") -> list[dict]:
    """The rerun's judged rows that scored below their baseline draw, on pass bits or `metric`; unjudged rows are neither. #690, #693, #733."""
    from harness import holdout, paired
    was = paired.draws(before, metric=metric)
    seen: Counter = Counter()
    out = []
    for r in sorted(after, key=lambda r: (holdout.base_id(r["case_id"]), paired.repeat_index(r["case_id"]))):
        k = holdout.base_id(r["case_id"])
        i = seen[k]
        seen[k] += 1
        now = paired._score(r, metric)
        then = was[k][i] if i < len(was.get(k, ())) else None
        if now is not None and then is not None and now < then:
            out.append(r)
    return out


def _paired(before: list[dict], after: list[dict], lane: str = ""):
    """The served candidate against itself across two runs on the cases both ran (see paired.nested), its lost rows, and how many cases only one ran. #733, #1496."""
    from harness import adopt, holdout, paired, winners
    metric = _metric(lane)
    before, after, left = paired.nested(before, after)
    note = (f"; paired on the {len({holdout.base_id(r['case_id']) for r in before})} cases both runs ran, "
            f"{left} only one ran left out" if left else "")
    cell = paired.pair(before, after, same_repeat=True, metric=metric)
    if lane in winners.STRATIFIED and not cell.refused:
        def as_(name, rows):
            return [{**r, "candidate": name,
                     "case_id": f"{holdout.base_id(r['case_id'])}#{paired.repeat_index(r['case_id'])}"}
                    for r in rows]
        got = adopt.lane_cell(as_("baseline", before) + as_("rerun", after), "baseline", "rerun",
                              lane, against="incumbent")
        cell = dataclasses.replace(got, deff=cell.deff)
    return cell, _lost(before, after, metric), note


def _loss_power(before: list[dict], after: list[dict], cell, lane: str) -> str:
    """Why the self-pairing could not see a loss of the lane's adopt effect at power.TARGET, naming the shared cases and the minimum; '' when it could. #1504."""
    from harness import adopt, holdout, paired, power, sweeps
    metric = _metric(lane)
    shared = paired.nested(before, after)[0]
    rates, repeat, rho = power.loss_odds(shared, cell.deff, metric, sweeps._floor({"": shared}, metric))
    effect, target = power.effect_for(lane), power.TARGET
    got = power.power(rates, effect, repeat, adopt.ALPHA, rho)
    if got >= target:
        return ""
    need = power.cases_needed(rates, effect, rho=rho, stochastic=repeat > 1, alpha=adopt.ALPHA,
                              target=target, cap=repeat)
    k = len({holdout.base_id(r["case_id"]) for r in shared})
    least = f"needs {need}" if need else f"no {power.MAX_CASES} reach it"
    return (f"; power {got:.2f} under {target} to see a loss of {effect:.2f} per cell on {k} shared cases "
            f"at repeat {repeat}, {least}")


def _class_of(rows: list[dict]) -> str:
    got = Counter(r.get("failure_class") or "" for r in rows if not r["passed"])
    got.pop("", None)
    return got.most_common(1)[0][0] if got else ""


def _reason(cls: str) -> str:
    from harness import reasons
    return reasons.CLASSES.get(cls, ("", reasons.CANDIDATE))[1]


def _only_run(job: dict) -> bool:
    """The job ran just the cases the served model lacked, so its baseline shares none to pair on. #2242."""
    argv_ = job.get("argv") or []
    return "--only" in (json.loads(argv_) if isinstance(argv_, str) else argv_)


def judge(conn, rv: dict, job: dict | None) -> tuple[str, str, str, str, int | None]:
    """(outcome, reason, failure_class, detail, run_id) for one finished re-run."""
    from harness import adopt, reasons, runs
    if job is None:
        return CANCELLED, reasons.HARNESS, "", "the job was cancelled before it ran", None
    run = conn.execute("SELECT * FROM runs WHERE job_id = ? ORDER BY id DESC LIMIT 1",
                       (job["id"],)).fetchone()
    if run is None and job["state"] == CANCELLED:
        return CANCELLED, reasons.HARNESS, "", f"job {job['id']} was cancelled and stored no run", None
    if run is None:
        from harness import job_state as js
        said = f": {job['note']}" if job.get("reason") == js.NEVER_FITS and job.get("note") else ""
        return (UNRUN, reasons.HARNESS, "",
                f"job {job['id']} {job['state']} rc={job['rc']} and stored no run{said}", None)
    rid = run["id"]
    mine = runs.rows(conn, rid, rv["candidate_id"])
    if not mine:
        return UNRUN, reasons.HARNESS, "", f"run {rid} has no row for {rv['spec']}", rid
    lane = rv["lane"]
    if not _working(mine, lane):
        cls = _class_of(mine)
        why = _reason(cls)
        return (UNRUN if why == reasons.HARNESS else FAILED, why, cls,
                f"{rv['spec']} passed 0 of {len(mine)} in run {rid}", rid)
    shared = weak = ""
    if rv["baseline_run_id"] and not _only_run(job):
        before = runs.rows(conn, rv["baseline_run_id"], rv["candidate_id"])
        cell, lost, shared = _paired(before, mine, lane)
        if cell.refused:
            return (UNRUN, reasons.HARNESS, "", f"run {rid} cannot be paired with baseline run "
                    f"{rv['baseline_run_id']}: {cell.refused}; run {rid} is the baseline for the "
                    "next re-run", rid)
        if cell.lost > cell.gained and cell.p <= adopt.ALPHA:
            cls = _class_of(lost)
            on = f" on {_compared_on(lane)}" if _compared_on(lane) else ""
            return (REGRESSED, _reason(cls), cls,
                    f"{rv['spec']} {cell.lost} lost against {cell.gained} gained{on} vs run "
                    f"{rv['baseline_run_id']}, p={cell.p:.3f}{shared}", rid)
        weak = _loss_power(before, mine, cell, lane)
    inc =conn.execute("SELECT id FROM candidates WHERE spec = ?",
                       (rv["incumbent"],)).fetchone() if rv["incumbent"] else None
    theirs = runs.rows(conn, rid, inc["id"]) if inc else []
    if theirs:
        key_s, key_i = mine[0]["candidate"], theirs[0]["candidate"]
        cell, p, _ = adopt.paired_p(mine + theirs, key_s, key_i, lane)
        if cell.gained > cell.lost and p <= adopt.ALPHA:
            on = f" on {_compared_on(lane)}" if _compared_on(lane) else ""
            return (REGRESSED, reasons.CANDIDATE, "",
                    f"the incumbent {rv['incumbent']} now beats {rv['spec']}, "
                    f"{cell.gained} gained against {cell.lost} lost{on}, p={p:.3f}", rid)
    passed = sum(r["passed"] for r in mine)
    said = f"{rv['spec']} passed {passed} of {len(mine)}{_scored(mine, lane)}{shared}"
    if weak:
        return (UNDERPOWERED, reasons.CANDIDATE, "",
                f"{said}{weak}; run {rid} is the next baseline", rid)
    return PASSED, reasons.CANDIDATE, "", said, rid


def _stale_continuation(conn, job: dict | None) -> bool:
    """A continuation (--resume) that exited watch.STALE: its exam changed and nothing was resumed; a run attached from its earlier slices does not change that. #2458, #2502."""
    from evals import watch
    from harness import job_state as js
    return (job is not None and job["state"] == js.FAILED and job["rc"] == watch.STALE
            and "--resume" in [str(a) for a in job["argv"]])


def _fresh_argv(argv: list) -> list[str]:
    """argv without --out or --resume: the same re-run from its first case, into a new run."""
    got, skip = [], False
    for a in map(str, argv):
        if skip:
            skip = False
        elif a == "--out":
            skip = True
        elif a != "--resume" and not a.startswith("--out="):
            got.append(a)
    return got


def _resume(conn, rv: dict, job: dict, now: float, add, fresh: bool = False) -> dict | None:
    """Queue a paused re-run's continuation, or with `fresh` a stale one's re-run from scratch, and repoint the reverification in one commit; None if another settle did. #1403, #1755, #2458."""
    from harness import job_state as js
    from harness import job_release, runs
    from harness import job_settle
    run = None if fresh else runs.for_job(conn, int(job["id"]))
    argv = _fresh_argv(job["argv"]) if fresh else (
        job["argv"] if run is None else job_settle.resume_argv(job["argv"], runs.run_dir(run["path"])))
    cwd, argv = job_release.continuation(job, argv)

    def own(jobs):
        return conn.execute("UPDATE reverifications SET job_id = ? WHERE id = ? AND job_id = ?",
                            (int(jobs[0]["id"]), rv["id"], int(job["id"]))).rowcount or None
    got, rows = js.add_owned(conn, [(argv, {
        "title": job["title"] or f"reverify {rv['lane']}: {rv['spec']}", "cwd": cwd,
        "priority": PRIORITY, "requested_by": REQUESTED_BY})], own, add)
    if got is None:
        return None
    nxt = rows[0]
    return {"id": rv["id"], "lane": rv["lane"], "spec": rv["spec"], "paused": job["id"], "job": nxt["id"],
            "out": None if run is None else str(runs.run_dir(run["path"])), **({"fresh": True} if fresh else {})}


def _settle(conn, rv_id: int, outcome: str, **cols) -> bool:
    """The one writer of a reverification's outcome: compare-and-swap off unsettled; False if another settled it. #1739."""
    sets = "".join(f", {k} = ?" for k in cols)
    return conn.execute(f"UPDATE reverifications SET outcome = ?{sets} WHERE id = ? AND outcome = ''",
                        (outcome, *cols.values(), rv_id)).rowcount == 1


def _expired(conn, rv: dict, job: dict | None, now: float, write: bool) -> dict | None:
    """A re-run whose job waited pending past PENDING_EXPIRY_S: job cancelled, settled unrun, one alert; None while it may wait. #1765."""
    from harness import cuts, reasons
    from harness import job_state as js
    from harness import workqueue as wq
    waited = now - float(rv["queued_at"] or now)
    if job is None or job["state"] != js.PENDING or waited < PENDING_EXPIRY_S:
        return None
    name = wq.label(job["id"])
    detail = (f"job {name} waited {waited / 3600.0:.0f} h pending, past reverify_pending_expiry "
              f"({PENDING_EXPIRY_S / 3600.0:.0f} h), and was cancelled; it waited on: {job.get('note') or 'the queue'}")
    if write:
        if not js.move(conn, job["id"], js.PENDING, js.CANCELLED, js.EXPIRED,
                       f"cancelled: reverification {rv['id']} waited past reverify_pending_expiry"):
            return None
        if not _settle(conn, rv["id"], UNRUN, reason=reasons.HARNESS, failure_class="", detail=detail[:300],
                       run_id=None, settled_at=now):
            return None
        conn.commit()
        cuts.cut("reverify_pending_expiry", f"reverify {rv['lane']}: job {name} never started", dropped=1, conn=conn)
        from harness import paused_jobs
        paused_jobs._alert(f"reverify {rv['lane']} ({rv['spec']}) settled unrun: {detail}")
    return {"id": rv["id"], "lane": rv["lane"], "spec": rv["spec"], "outcome": UNRUN, "reason": reasons.HARNESS,
            "failure_class": "", "detail": detail, "run_id": None}


def settle(conn, *, now: float, write: bool = True, add=None, resumed: list | None = None) -> list[dict]:
    """Judge every queued re-run whose job finished; a paused one is resumed into `resumed`, never judged. #1403."""
    from harness import machine_scope
    from harness import workqueue as wq
    out = []
    # Another machine's re-run is its own to judge, and its paused job to resume into its queue. #1929.
    here, mine = machine_scope.here(conn, "reverifications.mine")
    for r in conn.execute(f"SELECT * FROM reverifications WHERE outcome = '' AND {here} ORDER BY id", mine).fetchall():
        rv = dict(r)
        job = wq.get(rv["job_id"], conn=conn) if rv["job_id"] is not None else None
        expired = _expired(conn, rv, job, now, write)
        if expired is not None:
            out.append(expired)
            continue
        if job is not None and job["state"] in (wq.PENDING, wq.RUNNING):
            continue
        stale = _stale_continuation(conn, job)
        if job is not None and (job["state"] == wq.PAUSED or stale):
            if write:
                try:
                    got = _resume(conn, rv, job, now, add or wq.add, fresh=stale)
                except ValueError as e:
                    got = {"id": rv["id"], "lane": rv["lane"], "spec": rv["spec"], "paused": job["id"],
                           "job": None, "out": None, "refused": str(e)}
                if got is not None and resumed is not None:
                    resumed.append(got)
            continue
        outcome, reason, cls, detail, rid = judge(conn, rv, job)
        if write and not _settle(conn, rv["id"], outcome, reason=reason, failure_class=cls, detail=detail[:300],
                                 run_id=rid, settled_at=now):
            continue
        if write and outcome in (PASSED, UNDERPOWERED):
            from harness import incumbent_down
            incumbent_down.clear(rv["lane"], ran_at=rv["queued_at"])
        out.append({"id": rv["id"], "lane": rv["lane"], "spec": rv["spec"],
                    "outcome": outcome, "reason": reason, "failure_class": cls,
                    "detail": detail, "run_id": rid})
    if write:
        conn.commit()
    return out


def flags(conn) -> dict[str, dict]:
    """lane -> its newest settled re-run, for lanes where that re-run is FLAGGED: failed, regressed or unrun."""
    found = served(conn)
    out = {}
    for lane, item in found.items():
        row = _latest(conn, lane, item["candidate_id"], settled=True)
        if row and row["outcome"] in FLAGGED:
            out[lane] = row
    return out


def check(conn, *, now: float | None = None, facts: dict | None = None, lane: str = "",
          dry_run: bool = False, add=None, force: bool = False) -> dict:
    """Settle finished re-runs, then queue one for each lane a trigger fired on; force re-runs a down incumbent before its spacing. #2168."""
    from harness import memory_store as ms
    from harness import workqueue as wq
    now = time.time() if now is None else now
    want = L.canonical(lane)
    facts = facts if facts is not None else ms.this_machine()
    if not dry_run:
        ms.remember_machine(conn, facts)
    resumed: list[dict] = []
    from harness import parked_jobs
    cancelled = [] if dry_run else parked_jobs.cancel(conn, now=now)
    settled = settle(conn, now=now, write=not dry_run, add=add, resumed=resumed)
    planned = plan(conn, now=now, facts=facts, lane=lane, force=force)
    queued = []
    from harness import hold
    held = hold.active(conn, now)
    if not dry_run and held is None:
        for entry in planned:
            if entry["triggers"] and not entry["skip"]:
                queued.append(_queue(conn, entry, now, add or wq.add))
    from harness import incumbent_fill
    filled = incumbent_fill.check(conn, now=now, dry_run=dry_run, add=add, held=held is not None, lane=want)
    return {"settled": settled, "resumed": resumed, "planned": planned, "queued": queued, "dry_run": dry_run,
            "held": hold.line(held, now) if held else "", "filled": filled, "cancelled": cancelled}
