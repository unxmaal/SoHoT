"""Holdout case sources for a closed lane: screened offline on licence, contamination, saturation and discrimination; the owner approves each by PR (#2249)."""
from __future__ import annotations

import re
import statistics
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from harness import cuts

HF, GEN = "hf", "generator"
PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"
PROPOSED, REJECTED, PENDING = "proposed", "rejected", "pending"
SCREENS = ("licence", "contamination", "saturation", "discrimination")
#: Fewest rows a rate is read from before it says anything.
MIN_ROWS = 20
#: Fewest rows on each side of the median date before the older side's lead over the newer one counts.
MIN_DATED = 8
#: How much more the incumbent passes the older half of a dated source than the newer half before it is called memorised.
DATE_GAP = 0.25
#: Share of probed rows the incumbent continues verbatim before the source is called memorised.
RECALL_HITS = 0.2
#: Fewest probed rows before the recall hit share is read.
MIN_PROBED = 5
#: How far under the incumbent a known-weaker model must score.
WEAKER_GAP = 0.1
SEARCH_LIMIT = 10
REGISTRY_TIMEOUT_S = 20
LICENSE_IDS = {"apache-2.0": "Apache-2.0", "mit": "MIT", "cc-by-4.0": "CC BY 4.0", "cc-by-sa-4.0": "CC BY-SA 4.0",
               "cc0-1.0": "CC0 1.0", "bsd-3-clause": "BSD-3-Clause", "generated": "generated"}
ANSWER_FIELDS = ("answer", "answers", "label", "labels", "solution", "canonical_solution", "target", "test", "tests",
                 "test_list", "reference", "transcription", "entities", "spans")
#: Answer columns a lane's checker can score beyond the general ones.
LANE_FIELDS = {"pii": ("privacy_mask", "pii_spans", "ner_tags"), "extract": ("output", "extracted", "json", "fields"),
               "stt": ("text", "transcript", "sentence"), "ocr": ("text", "ground_truth"), "tts": ("text",)}
#: Dataset-search terms per lane; a lane without a line is grown by generators only.
LANE_QUERIES = {
    "code": ("code generation unit tests", "programming problems tests"),
    "extract": ("information extraction json",),
    "decide": ("question answering answerable",),
    "retrieval": ("passage retrieval questions",),
    "stt": ("speech transcription",),
    "tts": ("text normalization numbers",),
    "ocr": ("ocr transcription",),
    "pii": ("pii detection",),
    "claims": ("claim verification",),
    "web": ("html extraction",),
    "agent": ("agentic tool use tasks",),
}


@dataclass(frozen=True)
class Row:
    id: str
    date: str = ""
    #: The source text a recall probe continues from.
    text: str = ""


@dataclass(frozen=True)
class Source:
    id: str
    kind: str
    lane: str
    license: str
    answer_field: str = ""
    url: str = ""
    rows: tuple = ()


@dataclass
class Evidence:
    """What a small sample of one source showed: draws per row id for the incumbent and a known-weaker model, recall overlap, planted-answer passes."""
    incumbent: dict = field(default_factory=dict)
    weaker: dict = field(default_factory=dict)
    recall: dict = field(default_factory=dict)
    planted: dict = field(default_factory=dict)
    weaker_name: str = ""
    #: The sampled rows with their dates and source text, for a source whose rows the registry metadata does not carry.
    rows: tuple = ()


Sampler = Callable[[Source], Evidence]


def _mean(draws: dict, ids) -> tuple[float | None, int]:
    vals = [statistics.fmean(draws[i]) for i in ids if draws.get(i)]
    return (statistics.fmean(vals) if vals else None), len(vals)


def licence(src: Source) -> tuple[str, str]:
    from evals.benchmark_import import ALLOWED_LICENSES
    got = LICENSE_IDS.get((src.license or "").strip().lower(), src.license)
    if got in ALLOWED_LICENSES:
        return PASS, got
    return FAIL, f"{src.license or 'no licence'} is not an allowed licence"


def contamination(src: Source, ev: Evidence) -> tuple[str, str]:
    """Rejected on a recall hit share or an older-half pass rate well above the newer half; a generated source cannot be memorised."""
    from harness import contamination as c
    if src.kind == GEN:
        return PASS, "generated from a seed: nothing to memorise"
    said, bad = [], []
    probed = [v for v in ev.recall.values() if v is not None]
    if len(probed) >= MIN_PROBED:
        share = sum(1 for v in probed if v >= c.HIT) / len(probed)
        said.append(f"recall probe {share:.2f} of {len(probed)} continued verbatim")
        if share > RECALL_HITS:
            cuts.cut("holdout_sources_recall_hits", f"{src.id} rejected: {share:.2f} of probed rows recalled", kept=0, dropped=len(probed))
            bad.append(f"the incumbent continues {share:.0%} of {len(probed)} probed rows verbatim")
    dated = sorted((r.date, r.id) for r in (src.rows or ev.rows) if r.date and ev.incumbent.get(r.id))
    if dated and len(dated) < 2 * MIN_DATED:
        cuts.cut("holdout_sources_min_dated", f"{src.id} date gap withheld on {len(dated)} dated rows", kept=0, dropped=len(dated))
    if len(dated) >= 2 * MIN_DATED:
        half = len(dated) // 2
        old, _ = _mean(ev.incumbent, [i for _, i in dated[:half]])
        new, _ = _mean(ev.incumbent, [i for _, i in dated[half:]])
        said.append(f"pass {old:.2f} before {dated[half][0]}, {new:.2f} after")
        if old - new > DATE_GAP:
            cuts.cut("holdout_sources_date_gap", f"{src.id} rejected: older rows pass {old:.2f}, newer {new:.2f}", kept=0, dropped=len(dated))
            bad.append(f"the incumbent passes {old:.2f} of rows before {dated[half][0]} and {new:.2f} after")
    if bad:
        return FAIL, "; ".join(bad)
    if len(probed) < MIN_PROBED:
        cuts.cut("holdout_sources_min_probed", f"{src.id} recall probe withheld on {len(probed)} rows", kept=0, dropped=len(probed))
        return UNKNOWN, "recall probe not run on a sample"
    return PASS, "; ".join(said)


def saturation(src: Source, ev: Evidence) -> tuple[str, str]:
    from harness import holdout
    rate, n = _mean(ev.incumbent, [r.id for r in src.rows] or list(ev.incumbent))
    if n < MIN_ROWS:
        cuts.cut("holdout_sources_min_rows", f"{src.id} saturation withheld on {n} rows", kept=0, dropped=n)
        return UNKNOWN, f"the incumbent has draws on {n} of the {MIN_ROWS} rows a rate needs"
    if rate >= holdout.SATURATED or rate <= 1 - holdout.SATURATED:
        return FAIL, f"the incumbent passes {rate:.2f} of {n} rows: no headroom to separate a challenger"
    return PASS, f"the incumbent passes {rate:.2f} of {n} rows"


def discrimination(src: Source, ev: Evidence) -> tuple[str, str]:
    ids = [i for i in ([r.id for r in src.rows] or list(ev.incumbent)) if ev.incumbent.get(i) and ev.weaker.get(i)]
    inc, _ = _mean(ev.incumbent, ids)
    weak, nw = _mean(ev.weaker, ids)
    if weak is None or inc is None:
        return UNKNOWN, "no known-weaker model has draws on the sample"
    if len(ids) < MIN_ROWS:
        cuts.cut("holdout_sources_min_rows", f"{src.id} discrimination withheld on {len(ids)} rows", kept=0, dropped=len(ids))
        return UNKNOWN, f"the incumbent and {ev.weaker_name or 'the weaker model'} share draws on {len(ids)} of the {MIN_ROWS} rows a gap needs"
    if inc - weak < WEAKER_GAP:
        cuts.cut("holdout_sources_weaker_gap", f"{src.id} rejected: weaker model {weak:.2f} against {inc:.2f}", kept=0, dropped=nw)
        return FAIL, f"{ev.weaker_name or 'the weaker model'} scores {weak:.2f} against the incumbent's {inc:.2f}"
    if not ev.planted:
        return UNKNOWN, f"{ev.weaker_name or 'the weaker model'} scores {weak:.2f} against {inc:.2f}; no planted wrong answer was run"
    passed = [i for i, ok in ev.planted.items() if ok]
    if passed:
        return FAIL, f"a planted wrong answer passes {len(passed)} of {len(ev.planted)} rows"
    return PASS, f"{ev.weaker_name or 'the weaker model'} scores {weak:.2f} against {inc:.2f}; {len(ev.planted)} planted wrong answers all fail"


def screen(src: Source, ev: Evidence | None = None) -> dict:
    """One source's four screens and what they add up to: rejected on any fail, proposed when all pass, else pending the unknowns."""
    ev = ev or Evidence()
    got = {"licence": licence(src), "contamination": contamination(src, ev),
           "saturation": saturation(src, ev), "discrimination": discrimination(src, ev)}
    marks = [s for s, _ in got.values()]
    state = REJECTED if FAIL in marks else PENDING if UNKNOWN in marks else PROPOSED
    return {"source": src.id, "kind": src.kind, "lane": src.lane, "url": src.url, "state": state,
            "screens": {k: {"status": s, "why": w} for k, (s, w) in got.items()}}


def _licence_id(license_id: str) -> str:
    return LICENSE_IDS.get((license_id or "").strip().lower(), license_id or "")


def _fields(card: dict) -> list[str]:
    feats = ((card or {}).get("dataset_info") or {})
    feats = feats[0] if isinstance(feats, list) and feats else feats
    feats = (feats or {}).get("features") or []
    return [f.get("name", "") if isinstance(f, dict) else str(f) for f in feats]


def registry_datasets(query: str, limit: int) -> list[dict]:
    """The registry's dataset list for a search term: metadata only, [] when offline or refused."""
    import httpx
    try:
        with cuts.timeout("holdout_sources_registry_timeout_s", f"huggingface dataset search {query!r}"):
            r = httpx.get("https://huggingface.co/api/datasets", timeout=REGISTRY_TIMEOUT_S,
                          params={"search": query, "limit": limit, "sort": "downloads", "direction": -1, "full": "true"})
        r.raise_for_status()
        return r.json()
    except Exception:  # noqa: BLE001 - offline or rate-limited: report nothing for this query
        return []


def hf_search(lane: str, get=registry_datasets, limit: int = SEARCH_LIMIT) -> list[Source]:
    """Datasets whose card names a checkable answer field for the lane's task: registry metadata only, no rows."""
    out: dict[str, Source] = {}
    for query in LANE_QUERIES.get(lane, ()):
        found = get(query, limit)
        if len(found) >= limit:
            cuts.cut("holdout_sources_search_limit", f"{lane} query {query!r} read {limit} datasets", kept=0, dropped=0)
        for d in found:
            card = d.get("cardData") or {}
            hit = next((f for f in _fields(card) if f in ANSWER_FIELDS + LANE_FIELDS.get(lane, ())), "")
            lic = card.get("license") or next((t.split(":", 1)[1] for t in d.get("tags") or [] if t.startswith("license:")), "")
            lic = lic[0] if isinstance(lic, list) and lic else lic
            if hit and d["id"] not in out:
                out[d["id"]] = Source(f"hf:{d['id']}", HF, lane, _licence_id(str(lic)), hit, f"https://huggingface.co/datasets/{d['id']}")
    return list(out.values())


def _case_ids(directory: Path) -> tuple[str, ...]:
    from harness import holdout
    ids = []
    for f in sorted(directory.glob("*.yaml")):
        m = re.search(r"^id: (\S+)", f.read_text(encoding="utf-8")[:2000], re.M)
        if m:
            ids.append(holdout.base_id(m.group(1)))
    return tuple(dict.fromkeys(ids))


def generators(lane: str, cases: Path | None = None) -> list[Source]:
    """The lane's generator importers and the case ids each already put in the exam."""
    from evals import importers
    root = Path(cases or importers.CASES) / lane
    return [Source(f"gen:{s.name}", GEN, lane, "generated", "", "", tuple(Row(i) for i in _case_ids(root / s.name)))
            for s in importers.REGISTRY if s.lane == lane and s.name.endswith("_synth") and (root / s.name).is_dir()]


@dataclass(frozen=True)
class Reference:
    """A model known to do worse than the lane's incumbent: what runs it, the day it was recorded, and why it is weaker."""
    spec: str
    set_on: str
    why: str
    #: The queued canary job that has yet to prove the gap; while set, the spec is not used to screen or sample.
    job: int = 0


#: The weaker reference per text lane. A lane without one cannot pass discrimination; its source waits, and says so.
REFERENCES = {
    "extract": Reference("mlx-community/Qwen2.5-1.5B-Instruct-4bit", "2026-12-01",
                         "the 7B of its own family, which holds the lane; the 1.5B scored 2 of 9 and 3 of 6 on the svg and web lanes it once held"),
    "pii": Reference("pii-regex", "2026-12-01", "the lane's previous incumbent: 74% of the holdout against the privacy filter's 86% (#603, #2222)"),
    "code": Reference("LiquidAI/LFM2.5-350M", "2026-12-01", "the canary's code-known-worse pair: it loses to the incumbent on a stored paired run (run 378)"),
    "web": Reference("mlx-community/Qwen2.5-1.5B-Instruct-4bit", "2026-12-01", "the lane's previous default, which scored 3 of 6"),
    "svg": Reference("mlx-community/Qwen2.5-1.5B-Instruct-4bit", "2026-12-01", "the lane's previous default, which scored 2 of 9"),
    "agent": Reference("mlx-community/Qwen3-4B-Instruct-2507-4bit", "2026-12-01",
                       "stored as q3-4b: 0.06 against the incumbent's 0.67 on the 1174 current cases over 8 runs, far past the incumbent's 0.10 run-to-run spread"),
    "decide": Reference("llamacpp:Qwen3.5-0.8B-Q4_K_M", "2026-12-01",
                        "no stored model separates: every 4B decider sits within 0.08 of the incumbent and Nimble-9B-v2's 0.05 is crashed rows; the 0.8B of the incumbent's own base family is queued", job=4450),
    "claims": Reference("llamacpp:Qwen3.5-0.8B-Q4_K_M", "2026-12-01",
                        "no stored model is weaker: eval-4b and the 14B score 0.22 above the incumbent and eval-7b is the incumbent renamed; the 0.8B is queued", job=4451),
    "retrieval": Reference("embed:sentence-transformers/all-MiniLM-L6-v2", "2026-12-01",
                           "only bm25 and a better reranker are stored; the smallest sentence embedder is queued, and if it beats bm25 on the synonym cases no model is weaker there", job=4452),
}
#: Lanes that no source can grow, each with the day and reason the owner gave.
NO_SOURCE = {
    "music": ("2026-11-27", "dropped by the owner in #2182: its checks see adherence to the prompt, not quality, so more cases would not separate models"),
}
#: A text model that continues a row's words when the incumbent cannot (a token tagger or a pattern engine).
PROBE_FALLBACK = "mlx-community/Qwen2.5-7B-Instruct-4bit"


def reference_for(lane: str) -> Reference | None:
    """The lane's recorded weaker reference, else the model the canary already holds as known-worse in it."""
    if lane in REFERENCES:
        return REFERENCES[lane]
    from harness import canary
    for p in canary.PLANTS:
        if p.lane == lane and p.name.endswith("-known-worse"):
            return Reference(getattr(p, "challenger", ""), "", "the canary's known-worse plant")
    return None


def weaker_for(lane: str) -> str:
    ref = reference_for(lane)
    return ref.spec if ref and not ref.job else ""


def stored_sampler(conn) -> Sampler:
    """Evidence from the night's sample of the source when there is one, else the draws already in the store (a generator's cases only)."""
    from harness import holdout_sample
    taken = holdout_sample.samples()

    def sample(src: Source) -> Evidence:
        got = holdout_sample.evidence(taken.get(src.id))
        if src.kind != GEN or not src.rows:
            return got or Evidence()
        from harness import lane_gate, power
        ids = {r.id for r in src.rows}
        try:
            inc = lane_gate.profile(src.lane, {}, conn)[2]
        except Exception:  # noqa: BLE001 - a lane with no served incumbent has no stored draws
            inc = {}
        weak_name = weaker_for(src.lane)
        try:
            weak = power.served_profile(conn, src.lane, weak_name)[0] if weak_name else {}
        except Exception:  # noqa: BLE001
            weak = {}
        inc = {i: v for i, v in inc.items() if i in ids}
        weak = {i: v for i, v in weak.items() if i in ids}
        return Evidence(inc, {**weak, **(got.weaker if got else {})}, weaker_name=weak_name)
    return sample


def draft(res: dict) -> dict:
    """The importer PR the owner approves for a proposed source: the evidence, and what the PR adds. Writes no case."""
    lines = [f"- {k}: {v['status']}: {v['why']}" for k, v in res["screens"].items()]
    if res.get("sample"):
        lines.append(f"- sample: {res['sample']}")
    name = re.sub(r"\W+", "_", res["source"].split(":", 1)[1]).strip("_").lower()
    what = (f"evals/importers/{name}.py (pinned revision, licence, convert) and its negative-control test"
            if res["kind"] == HF else f"more cases from evals/importers/{name}.py")
    return {"title": f"Grow the {res['lane']} holdout from {res['source']}",
            "body": f"Proposed by discovery for the closed {res['lane']} lane; adds {what}.\n" + "\n".join(lines),
            "line": f"{res['lane']} holdout source {res['source']} passes all four screens; approve by PR: " + "; ".join(
                f"{k} {v['why']}" for k, v in res["screens"].items())}


def propose(conn, lanes: list[str] | None = None, *, sampler: Sampler | None = None, search=hf_search,
            gen=generators, gate: dict | None = None, keep: dict | None = None) -> dict:
    """For each closed lane, every candidate source screened; a proposed one carries its draft. No case is written."""
    from harness import lane_gate
    gate = gate if gate is not None else lane_gate.status(conn)
    closed = {g["lane"]: g for g in gate.get("closed") or []}
    from harness import holdout_sample
    sampler = sampler or stored_sampler(conn)
    taken = holdout_sample.samples()
    out = {}
    for lane in sorted(closed if lanes is None else [x for x in lanes if x in closed]):
        found = []
        for src in [*gen(lane), *search(lane)]:
            if keep is not None:
                keep[src.id] = src
            res = screen(src, sampler(src))
            res["sample"] = holdout_sample.summary(taken.get(src.id))
            if res["state"] == PROPOSED:
                res["draft"] = draft(res)
            found.append(res)
        ref = reference_for(lane)
        out[lane] = {"lacks": closed[lane].get("lacks", ""), "sources": found,
                     "reference": {"spec": ref.spec, "set_on": ref.set_on, "why": ref.why, "job": ref.job} if ref else None}
        if lane in NO_SOURCE and not found:
            out[lane]["no_source"] = " ".join(NO_SOURCE[lane])
    return out


def line(lane: str, got: dict) -> str:
    n = {s: sum(1 for r in got["sources"] if r["state"] == s) for s in (PROPOSED, PENDING, REJECTED)}
    said = (f"{lane}: {n[PROPOSED]} proposed, {n[PENDING]} pending a sample, {n[REJECTED]} rejected "
            f"of {len(got['sources'])} source(s); lacks {got['lacks']}")
    if got.get("no_source"):
        said += f"; no source: {got['no_source']}"
    if got["sources"] and not got.get("reference"):
        said += "; no weaker reference recorded, so no source can pass discrimination"
    elif got["sources"] and got["reference"].get("job"):
        said += f"; weaker reference pending canary job {got['reference']['job']}, so no source can pass discrimination yet"
    return said
