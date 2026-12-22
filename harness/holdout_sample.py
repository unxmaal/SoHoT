"""Night sample of a pending holdout source: rows through the lane's runner for the incumbent and a weaker reference, kept for the screens (#2257)."""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from harness import cuts
from harness.holdout_sources import GEN

DRAFT_TIMEOUT_S = 3600.0

FETCH_TIMEOUT_S = 20.0
#: Rows read from one source per sample.
SAMPLE_ROWS = 40
#: Days a sample stays current before the night job draws the source again.
SAMPLE_FRESH_DAYS = 14
#: Sources one night's job samples; the rest wait for the next night.
SAMPLE_SOURCES = 4
SAMPLES = "holdout-samples.json"
PROPOSALS = "holdout-proposals.json"
SERVER = "https://datasets-server.huggingface.co"
UNIT = "holdout-sample"
DAY_S = 86400.0
#: Input columns, in the order a row's question and passage are looked for.
QUESTION_FIELDS = ("question", "instruction", "prompt", "input")
PASSAGE_FIELDS = ("context", "source_text", "text", "document", "passage", "sentence")
DATE_FIELDS = ("date", "created_at", "created", "timestamp", "published")
MAX_ANSWER_CHARS = 200
Ask = Callable[[str, "object"], "int | None"]


def path(name: str) -> Path:
    from harness import paths
    return paths.home() / name


def _read(name: str) -> dict:
    p = path(name)
    if not p.exists():
        return {}
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{p} is not readable JSON, so the night sample cannot tell what it already drew: {exc}") from exc
    return got if isinstance(got, dict) else {}


def _write(name: str, got: dict) -> None:
    from harness import atomic_file
    p = path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(got, indent=1, sort_keys=True), encoding="utf-8")
    atomic_file.replace(tmp, p)


def samples() -> dict:
    """The stored sample of each source drawn so far, by source id."""
    return _read(SAMPLES)


def proposals() -> list[dict]:
    """The sources the last night's screens proposed, each with its draft and evidence."""
    return list(_read(PROPOSALS).get("sources") or [])


def fresh(entry: dict | None, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    return bool(entry) and now - float(entry.get("at") or 0) < SAMPLE_FRESH_DAYS * DAY_S


def egress_refusal(conn) -> str:
    """Why this machine may not read from Hugging Face now (#2245), "" when it may or the guard is not in this tree."""
    if importlib.util.find_spec("harness.egress") is None:
        return ""
    from harness import egress
    hold = egress.refusal(conn, 0)
    return hold.why if hold else ""


def _note_throttle(exc: BaseException) -> None:
    if importlib.util.find_spec("harness.egress") is None:
        return
    from harness import egress
    said = egress.detect(str(exc))
    if said:
        egress.stop(said)


def _get(url: str, params: dict) -> dict:
    import httpx
    with cuts.timeout("holdout_sample_fetch_timeout_s", f"datasets-server read of {params.get('dataset')}"):
        r = httpx.get(url, params=params, timeout=FETCH_TIMEOUT_S)
    r.raise_for_status()
    return r.json()


def fetch_rows(src, n: int | None = None, get=_get) -> list[dict]:
    """Up to `n` rows of a registry dataset through its rows API: a page of the first split, never the files."""
    n = SAMPLE_ROWS if n is None else n
    name = src.id.split(":", 1)[1]
    splits = (get(f"{SERVER}/splits", {"dataset": name}) or {}).get("splits") or []
    pick = next((s for s in splits if s.get("split") in ("train", "test", "validation")), splits[0] if splits else None)
    if not pick:
        return []
    got = get(f"{SERVER}/rows", {"dataset": name, "config": pick["config"], "split": pick["split"], "offset": 0, "length": n})
    rows = [r["row"] for r in (got or {}).get("rows") or []]
    if len(rows) >= n:
        cuts.cut("holdout_sample_rows", f"{src.id} sampled {n} rows", kept=len(rows), dropped=0)
    return rows


def _strings(v) -> list[str]:
    if isinstance(v, str):
        return [v] if v.strip() else []
    if isinstance(v, (list, tuple)):
        return [s for x in v for s in _strings(x)]
    if isinstance(v, dict):
        return _strings(next((v[k] for k in ("value", "text", "word") if k in v), ""))
    return []


def _first(row: dict, names, skip: str = "") -> str:
    return next((str(row[k]) for k in names if k != skip and isinstance(row.get(k), str) and row[k].strip()), "")


def _extract_case(src, row: dict) -> dict | None:
    answers = _strings(row.get(src.answer_field))
    if any(len(a) > MAX_ANSWER_CHARS for a in answers):
        cuts.cut("holdout_sample_max_answer_chars", f"{src.id} row dropped: an answer over {MAX_ANSWER_CHARS} characters", kept=0, dropped=1)
        return None
    if not answers:
        return None
    question, passage = _first(row, QUESTION_FIELDS), _first(row, PASSAGE_FIELDS)
    if not (question or passage):
        return None
    prompt = ("Answer the question from the text. Reply with only the answer, copied exactly as it appears in the text, "
              f"nothing else.\n\nQuestion: {question}") if question and passage else (question or passage)
    return {"modality": "extract", "prompt": prompt, "context": passage if question else "", "assert": {"equals": answers}}


def _pii_case(src, row: dict) -> dict | None:
    text = _first(row, PASSAGE_FIELDS)
    labels = list(dict.fromkeys(_strings(row.get(src.answer_field))))
    if not text or not labels:
        return None
    return {"modality": "pii", "prompt": text, "assert": {"pii": labels}}


#: A lane's row-to-case conversion; a lane without one is sampled by nobody, and its source stays pending.
CONVERT = {"extract": _extract_case, "pii": _pii_case}


def slug(source: str) -> str:
    return re.sub(r"\W+", "-", source).strip("-").lower()


def write_cases(src, rows: list[dict], root: Path) -> list[tuple[Path, dict]]:
    """The rows the lane's converter can make a case of, as case files under `root`; the loader checks each."""
    import yaml
    convert = CONVERT.get(src.lane)
    root.mkdir(parents=True, exist_ok=True)
    out = []
    for i, row in enumerate(rows):
        case = convert(src, row) if convert else None
        if case is None:
            continue
        f = root / f"hf-{slug(src.id)}-{i:04d}.yaml"
        f.write_text(yaml.safe_dump({"id": f.stem, **case}, sort_keys=False), encoding="utf-8")
        out.append((f, row))
    return out


def load(files: list[tuple[Path, dict]]) -> list[tuple]:
    """(case, its source row) for each file the loader accepts."""
    from evals import core
    got = []
    for f, row in files:
        try:
            got.append((core.load_case(f), row))
        except Exception:  # noqa: BLE001 - a row whose labels the loader refuses is not a case
            continue
    return got


def _row_of(case, raw: dict) -> dict:
    date = next((str(raw[k])[:10] for k in DATE_FIELDS if raw.get(k)), "")
    return {"id": case.id, "date": date, "text": _first(raw, PASSAGE_FIELDS)}


def runner_ask(lane: str, outdir: Path, gateway: str = "") -> Ask:
    """One case through the lane's own runner for `spec`: 1 pass, 0 fail (a cut or crashed reply fails), None when the model never ran."""
    from evals import run
    from harness import completion, reasons
    built: dict = {}

    def ask(spec: str, case) -> int | None:
        if spec not in built:
            built[spec] = run.build_runner(spec, gateway or completion.gateway_url(), outdir, modality=lane)
        row = built[spec].run(case)
        return None if (row.failure_class or "") in reasons.NEVER_RAN else int(bool(row.passed))
    return ask


def probe_model(spec: str, fallback: str) -> str:
    """The model that continues a row's text: the incumbent when it is a text model, else `fallback`."""
    from evals import run
    return spec if run.kind_of(spec) in run.TEXT_KINDS else fallback


def gateway_probe(model: str):
    from harness import completion, contamination
    return contamination.gateway_ask(completion.gateway_url()), model


def recall(rows: list[dict], model_ask, model: str) -> dict:
    """Overlap of the model's continuation with each row's hidden words; a row too short or a failed ask has none."""
    from harness import contamination as c
    out = {}
    for r in rows:
        parts = c.split_prefix(r["text"])
        if parts is None:
            continue
        try:
            out[r["id"]] = c.overlap(model_ask(model, c.INSTRUCTION + parts[0]), parts[1])
        except Exception:  # noqa: BLE001 - a probe that fails says nothing about the row
            continue
    return out


def planted(cases) -> dict:
    """Each case scored against an empty answer: a case it passes cannot tell a right answer from none."""
    from evals import core
    return {c.id: bool(core.score(c, "").passed) for c in cases}


def draw(spec: str, cases, ask: Ask) -> dict:
    got = {}
    for c in cases:
        v = ask(spec, c)
        if v is not None:
            got[c.id] = [v]
    return got


def sample(src, *, incumbent: str, weaker: str, fetch=fetch_rows, ask: Ask | None = None, probe=None,
           fallback: str = "", have_incumbent: bool = False, root: Path | None = None, now: float | None = None) -> dict:
    """One source's sample: the evidence the four screens read, with what ran and what could not."""
    now = time.time() if now is None else now
    out = {"at": now, "lane": src.lane, "incumbent_spec": incumbent, "weaker_spec": weaker, "note": ""}
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        tmp = Path(tmp)
        if src.kind == GEN:
            cases = load([(f, {}) for f in _spread(sorted(Path(_gen_dir(src)).glob("*.yaml")), SAMPLE_ROWS)])
        else:
            raw = fetch(src, SAMPLE_ROWS)
            cases = load(write_cases(src, raw, tmp / "cases"))
            if not cases:
                out["note"] = f"none of {len(raw)} rows made a {src.lane} case: no converter or no usable answer column"
        rows = [_row_of(c, r) for c, r in cases]
        cases = [c for c, _ in cases]
        ask = ask or runner_ask(src.lane, tmp)
        out["rows"] = rows
        out["incumbent"] = {} if have_incumbent else draw(incumbent, cases, ask)
        out["weaker"] = draw(weaker, cases, ask) if weaker else {}
        out["planted"] = planted(cases) if src.kind != GEN else {}
        if src.kind != GEN and cases:
            ask_text, model = (probe or gateway_probe)(probe_model(incumbent, fallback))
            out["recall"] = recall(rows, ask_text, model)
            out["probe_model"] = model
    return out


def _gen_dir(src) -> str:
    from evals import importers
    return str(Path(importers.CASES) / src.lane / src.id.split(":", 1)[1])


def _spread(cases: list, n: int) -> list:
    """`n` cases spaced evenly through the list, so a sample of a generator is not its first family."""
    if len(cases) <= n:
        return cases
    cuts.cut("holdout_sample_rows", f"a generator sampled {n} of {len(cases)} case files", kept=n, dropped=len(cases) - n)
    return [cases[i * len(cases) // n] for i in range(n)]


def summary(entry: dict | None) -> str:
    """One line of what a stored sample drew, "" when the source has none."""
    if not entry:
        return ""
    if entry.get("note"):
        return entry["note"]
    day = time.strftime("%Y-%m-%d", time.localtime(float(entry.get("at") or 0)))
    probe = f", recall probed with {entry['probe_model']}" if entry.get("probe_model") else ""
    return (f"{len(entry.get('rows') or [])} rows drawn {day}: incumbent {entry.get('incumbent_spec') or '?'}, "
            f"reference {entry.get('weaker_spec') or 'none'}{probe}")


def evidence(entry: dict | None):
    """The Evidence a stored sample gives the screens, None when the source has none."""
    from harness.holdout_sources import Evidence, Row
    if not entry:
        return None
    return Evidence(entry.get("incumbent") or {}, entry.get("weaker") or {}, entry.get("recall") or {},
                    entry.get("planted") or {}, entry.get("weaker_spec") or "",
                    rows=tuple(Row(r["id"], r.get("date", ""), r.get("text", "")) for r in entry.get("rows") or []))


def night(conn, *, now: float | None = None, propose=None, draw_one=None, gate=None, refuse=None) -> dict:
    """Sample up to SAMPLE_SOURCES pending sources, then rewrite the proposals the screens now make.

    A source is skipped while its sample is fresh. The run stops at the first closed gate (the idle rule) or
    refusal (the egress budget); the sources it did not reach stay pending for the next night."""
    from harness import contention, holdout_sources as hs, lane_gate
    now = time.time() if now is None else now
    refuse = refuse or egress_refusal
    gate = gate or contention.gate
    propose = propose or hs.propose
    draw_one = draw_one or sample
    done, stopped = [], ""
    kept: dict = {}
    got = propose(conn, keep=kept)
    queue = [(lane, r) for lane, g in got.items() for r in g["sources"] if r["state"] == hs.PENDING]
    store = samples()
    for lane, res in queue:
        if len(done) >= SAMPLE_SOURCES:
            cuts.cut("holdout_sample_sources", f"night sampled {SAMPLE_SOURCES} sources", kept=len(done), dropped=len(queue) - len(done))
            break
        if fresh(store.get(res["source"]), now):
            cuts.cut("holdout_sample_fresh_days", f"{res['source']} sampled again only after {SAMPLE_FRESH_DAYS} days", kept=0, dropped=1)
            continue
        ref = hs.reference_for(lane)
        if ref is None or ref.job:
            continue
        stopped = refuse(conn)
        if not stopped:
            idle, why = gate(conn)
            stopped = "" if idle else why
        if stopped:
            break
        src = kept[res["source"]]
        inc = lane_gate.profile(lane, {}, conn)[1]
        have = bool(hs.stored_sampler(conn)(src).incumbent)
        try:
            store[res["source"]] = draw_one(src, incumbent=inc, weaker=ref.spec, have_incumbent=have,
                                            fallback=hs.PROBE_FALLBACK, now=now)
        except Exception as exc:  # noqa: BLE001 - a source the fetch or runner cannot read stays pending
            _note_throttle(exc)
            store[res["source"]] = {"at": now, "lane": lane, "note": f"sample failed: {exc}"[:300], "rows": []}
        done.append(res["source"])
    _write(SAMPLES, store)
    final = propose(conn)
    found = [{**r, "lane": lane} for lane, g in final.items() for r in g["sources"] if r["state"] == hs.PROPOSED]
    _write(PROPOSALS, {"at": now, "sources": found})
    return {"sampled": done, "stopped": stopped, "proposed": [r["source"] for r in found]}


AGENT_TOOLS = ("Read,Edit,Write,Grep,Glob,Bash(git:*),Bash(uv run:*),Bash(make precheck),Bash(make lint),"
               "Bash(gh pr create --draft:*)")


def agent_prompt(res: dict) -> str:
    """What the agent is told to build for a proposed source; it opens a draft and nothing more."""
    d = res["draft"]
    return (f"Build the case importer for the holdout source {res['source']} (closed lane {res['lane']}).\n"
            f"Read one importer in evals/importers/ for the pattern and register yours in evals/importers/__init__.py. "
            f"Pin the dataset revision, record its licence, convert rows with the lane's checkable answer column, "
            f"and add the negative-control test the others have. Write no case file under evals/cases.\n"
            f"Run make precheck and the importer's test. Then open a DRAFT pull request with `gh pr create --draft`, "
            f"titled {d['title']!r}, whose body is:\n{d['body']}\n"
            f"Never merge it, never arm auto-merge, never mark it ready: the owner reviews it.")


def draft_job(source: str, conn=None) -> dict:
    """Queue the agent run for a proposed source, once: a job already queued for it comes back."""
    from harness import paths, resources
    got = next((r for r in proposals() if r["source"] == source), None)
    if got is None:
        raise ValueError(f"{source} is not a proposed holdout source; proposed: {', '.join(r['source'] for r in proposals()) or 'none'}")
    words = [sys.executable, "-m", "harness.cli", "holdout-sources", "--draft-run", source]
    return queue_once(words, f"holdout importer PR for {source}", resources.NETWORK, conn, paths.REPO)


def queue_once(words: list[str], title: str, resource: str, conn=None, cwd=None) -> dict:
    """Queue `words` unless the same command is already pending or running; that job comes back with `existed`."""
    from harness import memory_store as ms
    from harness import workqueue as wq
    own = conn is None
    conn = ms.connect() if own else conn
    try:
        for j in wq.pending(conn) + wq.running_here(conn):
            if j["argv"] == words:
                return {**j, "existed": True}
        return wq.add(words, title=title, cwd=str(cwd or ""), requested_by=UNIT, resource=resource, conn=conn)
    finally:
        if own:
            conn.close()


def draft_pr(source: str, *, run=None, repo: Path | None = None) -> dict:
    """Run the agent for a proposed source in its own worktree off origin/main; it opens a draft PR and never merges."""
    if run is None:
        run = subprocess.run
    from harness import paths
    got = next((r for r in proposals() if r["source"] == source), None)
    if got is None:
        raise ValueError(f"{source} is not a proposed holdout source")
    repo = repo or paths.REPO
    tree = path("holdout-drafts") / slug(source)
    branch = f"holdout-{slug(source)}"
    run(["git", "-C", str(repo), "fetch", "origin"], check=True, capture_output=True, text=True, timeout=120)
    run(["git", "-C", str(repo), "worktree", "add", "-B", branch, str(tree), "origin/main"], check=True,
        capture_output=True, text=True, timeout=120)
    argv = ["claude", "-p", agent_prompt(got), "--allowedTools", AGENT_TOOLS, "--permission-mode", "acceptEdits"]
    done = run(argv, cwd=str(tree), capture_output=True, text=True, timeout=DRAFT_TIMEOUT_S)
    return {"source": source, "branch": branch, "worktree": str(tree), "rc": done.returncode, "argv": argv}
