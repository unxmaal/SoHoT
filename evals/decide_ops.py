"""Decide cases from knowledge-base entries and routine logs, scrubbed and split by date (#2434).

    uv run python -m evals.decide_ops build --kb PAGES.txt [--out evals/ops_cases]
    uv run python -m evals.decide_ops report RESULTS.json [--cases evals/ops_cases]

PAGES.txt is a saved run of mcm-engine's read-only scroll_entries; the home's store is read through store.choose_read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import yaml

from evals import redact
from harness import intervals, privacy, store

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = Path(__file__).resolve().parent / "ops_cases"
HOLDOUT_SHARE = 0.2
#: Cases built per label source.
WANT = {"owner_decision": 20, "error_rule_fix": 20, "negative_entry": 10, "routine_ok": 35, "routine_flag": 15}
LABEL_SOURCES = tuple(WANT)
PROJECTS = re.compile(r"sohot|localharness|mcm-engine|infovore", re.I)
MAX_CHOICE = 240
MAX_CONTEXT = 900
_HEAD = re.compile(r"^#(\d+) \[(knowledge|error|negative|rule)\] (.*)")
_FIELD = re.compile(r"^  (summary|detail|tags|rationale|context|what_failed|why_failed|correct_approach|content|description):\s?(.*)")
_UPDATED = re.compile(r"updated=(\d{4}-\d\d-\d\d)")
_REF = re.compile(r"(?<![\w/])#\d+\b")
_SHA = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
_PREFIX = re.compile(r"^(?:sohot|localharness|infovore|mcm-engine)\s+#\d+[:,]?\s*", re.I)
_OWNER = re.compile(r"<ACCOUNT_\d+>|\[name\]")
_SUFFIX = re.compile(r"\s*\((?:[a-z-]+ )?#\d+(?:, #\d+)*\)\s*$", re.I)


def scrub(text: str, known: redact.Known | None = None) -> str:
    """`text` with machine paths, hosts, accounts and names replaced, and issue numbers and commit ids masked."""
    known = known if known is not None else redact.known_here()
    out = privacy.mask_home(redact.redact(text, known).text)
    names = privacy.name_pattern(ROOT)
    if names:
        out = names[1].sub("[name]", out)
    return _OWNER.sub("the owner", _SHA.sub("<sha>", _REF.sub("#N", out)))


def leaks(text: str, known: redact.Known | None = None) -> list[str]:
    """What a scrubbed text still carries that must not ship; empty when it is clean."""
    known = known if known is not None else redact.known_here()
    found = [f"redact:{cls}" for cls in redact.detect(text, known)]
    found += [f"privacy:{f.name}" for f in privacy.scan(text, "case")]
    return found


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _one_line(text: str, limit: int = MAX_CHOICE) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def _rank(*parts) -> str:
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()


def pick(items: list, n: int) -> list:
    """`n` items spaced evenly through `items`, so every part of the date range is drawn from."""
    if n >= len(items):
        return list(items)
    return [items[i * len(items) // n] for i in range(n)]


def parse_kb(text: str) -> list[dict]:
    """Entries {kind, id, head, date, fields} from saved scroll_entries pages."""
    rows, cur, field = [], None, None
    for line in text.splitlines():
        m = _HEAD.match(line)
        if m:
            cur = {"kind": m.group(2), "id": int(m.group(1)), "head": m.group(3).strip(), "date": "", "fields": {}}
            rows.append(cur)
            field = None
            continue
        if cur is None or line.startswith("--- page"):
            continue
        u = _UPDATED.search(line)
        if u and not cur["date"] and line.lstrip().startswith("hash="):
            cur["date"] = u.group(1)
            continue
        f = _FIELD.match(line)
        if f:
            field = f.group(1)
            cur["fields"][field] = f.group(2)
        elif field:
            cur["fields"][field] += "\n" + line
    return [r for r in rows if r["date"]]


def _case(cid: str, label: str, date: str, prompt: str, context: str, schema: dict, answers: dict, record: str) -> dict:
    return {"id": cid, "label_source": label, "date": date, "prompt": prompt, "context": context,
            "schema": schema, "answers": answers, "record": record}


def _enum(description: str, choices: list[str]) -> dict:
    return {"type": "enum", "description": description, "choices": choices}


def _ordered(cid: str, right: str, wrong: list[str]) -> list[str]:
    return sorted([right, *wrong], key=lambda c: _rank(cid, c))


def _distractors(cid: str, pool: list[str], right: str, n: int = 2) -> list[str]:
    seen, out = {right}, []
    for c in sorted(pool, key=lambda c: _rank(cid, c)):
        if c not in seen:
            seen.add(c)
            out.append(c)
        if len(out) == n:
            break
    return out


def _is_decision(row: dict) -> bool:
    tags = [t.strip() for t in row["fields"].get("tags", "").split(",")]
    return row["kind"] == "knowledge" and any(t in ("decision", "owner-decision") for t in tags) \
        and bool(PROJECTS.search(row["fields"].get("tags", "") + row["head"]))


def owner_cases(rows: list[dict], known=None) -> list[dict]:
    """Which outcome the owner decided, from a decision entry's detail, against two other decisions' outcomes."""
    picked = [r for r in rows if _is_decision(r) and 40 <= len(r["fields"].get("summary", "")) <= 600]
    outcomes = {r["id"]: _one_line(scrub(r["fields"]["summary"], known)) for r in picked}
    cases = []
    for r in picked:
        cid = f"ops-decision-{r['id']}"
        detail = scrub(r["fields"].get("detail") or "", known)
        topic = scrub(r["head"].replace("-", " "), known)
        context = _one_line(detail, MAX_CONTEXT) if detail.strip() else topic
        right = outcomes[r["id"]]
        wrong = _distractors(cid, [o for i, o in outcomes.items() if i != r["id"]], right)
        if len(wrong) < 2 or right in context:
            continue
        schema = {"decision": _enum("Which outcome did the owner decide for this situation?", _ordered(cid, right, wrong))}
        cases.append(_case(cid, "owner_decision", r["date"], "Decide what the owner chose in this situation.",
                           f"Topic: {topic}\n{context}", schema, {"decision": right}, f"knowledge/{r['id']}"))
    return cases


def _issue(text: str) -> str | None:
    m = re.search(r"sohot #(\d+)", text)
    return m.group(1) if m else None


def _lesson(head: str, known=None) -> str:
    return _one_line(_SUFFIX.sub("", _PREFIX.sub("", scrub(head, known))))


_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_./-]{5,}")
MIN_SHARED = 4


def _tokens(text: str) -> set[str]:
    return {w.lower().strip(".-/") for w in _TOKEN.findall(text) if "_" in w or "." in w or len(w) >= 9}


def link_errors(rows: list[dict]) -> list[tuple[dict, dict]]:
    """(error, FIXED rule) pairs on one issue whose text shares at least MIN_SHARED identifiers, best rule only, each rule once."""
    rules = defaultdict(list)
    for r in rows:
        body = r["fields"].get("content") or r["fields"].get("description", "")
        if r["kind"] == "rule" and _issue(r["head"]) and re.match(r"\s*FIXED", body):
            rules[_issue(r["head"])].append((r, _tokens(r["head"] + " " + body[:2500])))
    scored = []
    for e in rows:
        if e["kind"] != "error" or _issue(e["head"]) not in rules:
            continue
        et = _tokens(e["head"] + " " + e["fields"].get("context", ""))
        ranked = sorted(((len(et & rt), -r["id"], r) for r, rt in rules[_issue(e["head"])]), key=lambda s: s[:2], reverse=True)
        if ranked[0][0] >= MIN_SHARED and (len(ranked) == 1 or ranked[0][0] > ranked[1][0]):
            scored.append((ranked[0][0], e["id"], e, ranked[0][2]))
    out, used = [], set()
    for _, _, e, r in sorted(scored, key=lambda s: (-s[0], s[1])):
        if r["id"] not in used:
            used.add(r["id"])
            out.append((e, r))
    return sorted(out, key=lambda p: (p[0]["date"], p[0]["id"]))


def error_cases(rows: list[dict], known=None) -> list[dict]:
    """Which fix lesson resolved a failure: an error and the FIXED rule that cites its identifiers, among two other rules' lessons."""
    pairs = link_errors(rows)
    lessons = {r["id"]: _lesson(r["head"], known) for _, r in pairs}
    cases = []
    for e, rule in pairs:
        cid = f"ops-error-{e['id']}"
        err = _one_line(_PREFIX.sub("", scrub(e["head"], known)), MAX_CONTEXT)
        ctx = _one_line(scrub(e["fields"].get("context", ""), known), MAX_CONTEXT)
        right = lessons[rule["id"]]
        wrong = _distractors(cid, [v for k, v in lessons.items() if k != rule["id"]], right)
        if len(wrong) < 2:
            continue
        schema = {"fix": _enum("Which recorded lesson is the fix a passing test confirmed for this failure?", _ordered(cid, right, wrong))}
        cases.append(_case(cid, "error_rule_fix", e["date"], "Match this failure to the lesson that fixed it.",
                           f"Failure: {err}\nContext: {ctx}".strip(), schema, {"fix": right}, f"error/{e['id']}"))
    return cases


def negative_cases(rows: list[dict], known=None) -> list[dict]:
    """Should an action be taken: a negative entry's failed action (no) or its correct approach (yes), one per entry."""
    cases = []
    for r in rows:
        f = r["fields"]
        if r["kind"] != "negative" or not (f.get("what_failed") and f.get("correct_approach")):
            continue
        if not PROJECTS.search(r["head"] + " " + " ".join(f.values())):
            continue
        cid = f"ops-negative-{r['id']}"
        good = int(_rank(cid)[0], 16) % 2 == 0
        action = _one_line(scrub(f["correct_approach" if good else "what_failed"], known), MAX_CONTEXT)
        schema = {"take_action": {"type": "boolean", "description": "Should the agent take this action as described?"}}
        cases.append(_case(cid, "negative_entry", r["date"], "Decide whether this action should be taken.",
                           f"Area: {scrub(r['head'], known)}\nAction: {action}", schema, {"take_action": good},
                           f"negative/{r['id']}"))
    return cases


def _day(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d")


def _flag_schema() -> dict:
    return {"needs_action": {"type": "boolean",
                             "description": "Does this result need the owner or an agent to act, as opposed to routine?"}}


def routine_cases(conn, known=None, want: dict | None = None, machine_id: int | None = None) -> list[dict]:
    """Probe and job log lines: ones a person would pass over (no action) and ones that failed (flag), by the recorded outcome; one machine's when `machine_id` is given."""
    want = want or WANT
    rows = []
    scope, args = ("AND machine_id = ?", (machine_id,)) if machine_id is not None else ("", ())
    for i, at, lane, spec, outcome, reason, status, error, secs in store.read(
            conn, "lane_probes", f"SELECT id, at, lane, spec, outcome, reason, http_status, error, seconds FROM lane_probes "
            f"WHERE outcome IN ('up', 'skipped', 'down') {scope} ORDER BY id", args):
        lines = [f"probe of the {lane} lane", f"model: {spec or 'none'}", f"http_status: {status}",
                 f"seconds: {round(secs, 1) if secs is not None else 'none'}", f"reason: {reason or 'none'}",
                 f"error: {error or 'none'}"]
        flag = outcome == "down"
        if outcome in ("up", "skipped", "down"):
            rows.append(("probe", i, _day(at), (lane, spec, outcome, _day(at)), "\n".join(lines), flag))
    for i, title, kind, state, rc, note, out, start, end in store.read(
            conn, "jobs", "SELECT id, title, kind, state, rc, note, output, started_at, finished_at FROM jobs "
            f"WHERE state IN ('done','failed') AND finished_at IS NOT NULL {scope} ORDER BY id", args):
        secs = round(end - start) if start else "unknown"
        lines = [f"queued job: {title}", f"kind: {kind}", f"exit code: {rc}", f"seconds: {secs}",
                 f"note: {note or 'none'}", f"output: {out or 'none'}"]
        rows.append(("job", i, _day(end), (title.split(":")[0].split(" ")[0], state, _day(end)), "\n".join(lines), state == "failed"))
    cases = {"routine_ok": [], "routine_flag": []}
    for flag, label in ((False, "routine_ok"), (True, "routine_flag")):
        seen, pool = set(), []
        for kind, i, day, key, text, f in rows:
            if f is flag and key not in seen:
                seen.add(key)
                pool.append((kind, i, day, text))
        for kind, i, day, text in pick(pool, want[label]):
            cid = f"ops-{kind}-{i}"
            cases[label].append(_case(cid, label, day, "Decide whether this log line needs action.",
                                      scrub(text, known), _flag_schema(), {"needs_action": flag}, f"{kind}/{i}"))
    return cases["routine_ok"] + cases["routine_flag"]


def assign_split(cases: list[dict], share: float = HOLDOUT_SHARE) -> list[dict]:
    """Mark the newest cases holdout and the rest train, cutting on one date so no train case is newer than a holdout case."""
    ordered = sorted(cases, key=lambda c: (c["date"], c["id"]))
    if not ordered:
        return []
    cut = ordered[min(len(ordered) - 1, int(len(ordered) * (1 - share)))]["date"]
    return [{**c, "split": "holdout" if c["date"] >= cut else "train"} for c in ordered]


def case_yaml(case: dict) -> str:
    body = {
        "id": case["id"], "modality": "decide", "prompt": case["prompt"], "context": case["context"],
        "params": {"schema": case["schema"]}, "assert": {"answers": case["answers"]},
        "attribution": {"label_source": case["label_source"], "date": case["date"], "split": case["split"],
                        "record": case["record"], "generator": "evals/decide_ops.py"},
    }
    return ("# Built from a scrubbed knowledge-base entry or log line by evals/decide_ops.py; edit the builder, not this file.\n"
            + yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=100))


def build(kb_text: str, conn, known=None, want: dict | None = None,
          machine_id: int | None = None) -> tuple[list[dict], dict]:
    """The split cases and what was dropped, from KB pages and a store connection."""
    known = known if known is not None else redact.known_here()
    want = want or WANT
    rows = parse_kb(kb_text)
    built = {"owner_decision": owner_cases(rows, known), "error_rule_fix": error_cases(rows, known),
             "negative_entry": negative_cases(rows, known)}
    cases = [c for label, got in built.items() for c in pick(sorted(got, key=lambda c: (c["date"], c["id"])), want[label])]
    cases += routine_cases(conn, known, want, machine_id)
    clean, dropped = [], Counter()
    for c in cases:
        found = [f for s in _strings([c["context"], c["schema"], c["answers"]]) for f in leaks(s, known)]
        if found:
            dropped[found[0]] += 1
        else:
            clean.append(c)
    return assign_split(clean), dict(dropped)


def write_cases(cases: list[dict], out: Path) -> list[Path]:
    lane = out / "decide"
    lane.mkdir(parents=True, exist_ok=True)
    for old in lane.glob("ops-*.yaml"):
        old.unlink()
    paths = []
    for c in cases:
        p = lane / f"{c['id']}.yaml"
        p.write_text(case_yaml(c), encoding="utf-8")
        paths.append(p)
    return paths


def majority(values) -> tuple[str, int]:
    """The most common value and how many cases it covers."""
    return Counter(values).most_common(1)[0] if values else ("", 0)


def report(results: list[dict], meta: dict[str, dict], answers: dict[str, dict]) -> dict:
    """Per label source and split: accuracy with a Wilson interval beside the majority-answer baseline."""
    groups = defaultdict(list)
    for r in results:
        m = meta.get(r["case_id"])
        if m:
            for key in (m["label_source"], f"split:{m['split']}", "all"):
                groups[key].append((r, m))
    table = {}
    for key, items in sorted(groups.items()):
        k = sum(1 for r, _ in items if r.get("passed"))
        n = len(items)
        gold = [json.dumps(answers[r["case_id"]], sort_keys=True) for r, _ in items]
        top, hits = majority(gold)
        table[key] = {"n": n, "correct": k, "accuracy": round(k / n, 4), "wilson": intervals.wilson(k, n),
                      "majority_answer": top, "majority_accuracy": round(hits / n, 4)}
    return table


def _load_meta(cases: Path) -> tuple[dict, dict]:
    meta, answers = {}, {}
    for p in sorted((cases / "decide").glob("ops-*.yaml")):
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
        meta[raw["id"]] = raw["attribution"]
        answers[raw["id"]] = raw["assert"]["answers"]
    return meta, answers


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="evals.decide_ops")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write the cases")
    b.add_argument("--kb", required=True, help="saved scroll_entries pages")
    b.add_argument("--out", default=str(DEFAULT_OUT))
    b.add_argument("--machine-id", type=int, default=None, help="only this machine's probes and jobs (default: all)")
    r = sub.add_parser("report", help="per-source accuracy of a decide run over these cases")
    r.add_argument("results", help="results.json of evals.run")
    r.add_argument("--cases", default=str(DEFAULT_OUT))
    r.add_argument("--candidate", default="", help="only this candidate's rows")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        chosen = store.choose_read()
        print(f"store: {chosen.line()}", file=sys.stderr)
        if chosen.conn is None:
            print(f"store UNREAD {chosen.outcome}: {chosen.why}", file=sys.stderr)
            return 1
        try:
            cases, dropped = build(Path(a.kb).read_text(encoding="utf-8", errors="replace"), chosen.conn, machine_id=a.machine_id)
        except store.Unread as exc:
            print(f"store UNREAD {exc.outcome}: {exc.why}", file=sys.stderr)
            return 1
        finally:
            chosen.close()
        write_cases(cases, Path(a.out))
        print(json.dumps({"cases": len(cases), "by_label_source": Counter(c["label_source"] for c in cases),
                          "by_split": Counter(c["split"] for c in cases), "dropped_for_leaks": dropped}, indent=1))
        return 0
    meta, answers = _load_meta(Path(a.cases))
    data = json.loads(Path(a.results).read_text(encoding="utf-8"))
    rows = [r for r in (data["rows"] if isinstance(data, dict) else data) if not a.candidate or r.get("candidate") == a.candidate]
    print(json.dumps(report(rows, meta, answers), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
