"""Eval runs and their result rows, in the store. #410.

evals.run writes a run and its rows here as it finishes; results.json beside
the artifacts is an export for people. Every reader asks these tables, never
the runs directory by name, mtime or "newest receipt".
"""
from __future__ import annotations

import glob
import json
import time
from contextlib import contextmanager
from pathlib import Path

from harness import reasons

#: What a stored run is when its receipt does not say.
MEASURE, SCREEN = "measure", "screen"


@contextmanager
def store(conn=None):
    """`conn`, or a connection opened and closed around the block."""
    from harness import memory_store as ms
    from harness import store as _store
    conn = conn if conn is not None else (ms.migrating() or ms.lent())
    if conn is None:
        conn = _store.remembered_connection(ms.connect)
    if conn is not None:
        yield conn
        return
    opened = ms.connect()
    try:
        yield opened
    finally:
        opened.close()


def path_key(path) -> str:
    """A run's identity: its path under the runs dir, else its absolute path."""
    from harness import paths
    p = Path(path).expanduser()
    root = paths.runs()
    if not p.is_absolute():
        p = root / p
    try:
        return p.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(p.resolve())


def _epoch(generated) -> float | None:
    try:
        return time.mktime(time.strptime(str(generated), "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError, OverflowError):
        return None


def _split_case(case_id: str) -> tuple[str, int]:
    base, _, n = (case_id or "").partition("#")
    return base, int(n) if n.isdigit() else 1


def machine_for(conn, env: dict) -> int | None:
    """The machines row a receipt's environment names, inserted if new."""
    from harness import machine
    env = env or {}
    parts = [str(env.get(k) or "") for k in ("hw_model", "os", "arch")]
    if not any(parts):
        return None
    if parts[0] and not machine.os_family(parts[1]):
        # No OS named: the one machine with that board, as the merge decides.
        same = conn.execute("SELECT id FROM machines WHERE hw_model = ? AND "
                            "arch = ? AND os != ''", (parts[0], parts[2])).fetchall()
        if len(same) == 1:
            return same[0]["id"]
    # The same identity remember_machine writes, never platform.platform(). #415.
    fingerprint = machine.fingerprint(*parts, str(env.get("host") or ""))
    if not env.get("host"):
        # A receipt from before hosts: the one host that has claimed its board. #697.
        claimed = conn.execute("SELECT id FROM machines WHERE fingerprint = ? OR "
                               "fingerprint LIKE ? ESCAPE '\\'",
                               (fingerprint, _like(fingerprint) + "/%")).fetchall()
        if len(claimed) == 1:
            return claimed[0]["id"]
    else:
        from harness.memory_store import machines as _machines
        _machines._claim(conn, fingerprint)
    now = time.time()
    conn.execute(
        "INSERT OR IGNORE INTO machines (fingerprint, hw_model, os, arch, "
        "memory_gb, first_seen, last_seen) VALUES (?,?,?,?,?,?,?)",
        (fingerprint, parts[0], parts[1], parts[2],
         float(env.get("memory_gb") or 0), now, now))
    return conn.execute("SELECT id FROM machines WHERE fingerprint = ?",
                        (fingerprint,)).fetchone()["id"]


def _like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def here(conn) -> list[int]:
    """This machine's id, by fingerprint; [] before it has a row. #331, #415.

    One machine is one row now, so freshness and adoption no longer stand in
    hw_model for identity. hw_model stays a column for comparability.
    """
    from harness import memory_store as ms
    mid = ms.machine_row(conn)
    return [mid] if mid is not None else []


def served_for(conn, mine) -> list[int]:
    """This machine's id and the ids of machines whose newest run here named it as its client: runs it had a node serve. #2219."""
    mine = list(mine)
    if not mine:
        return mine
    marks = ",".join("?" * len(mine))
    newest = conn.execute(f"SELECT MAX(id) AS id FROM runs WHERE machine_id NOT IN ({marks}) "
                          "GROUP BY machine_id", tuple(mine)).fetchall()
    by = [(client_machine_id(conn, int(r["id"])), int(r["id"])) for r in newest]
    return mine + [int(conn.execute("SELECT machine_id FROM runs WHERE id = ?", (i,)).fetchone()[0])
                   for client, i in by if client in mine]


def _in(column: str, ids) -> tuple[str, tuple]:
    ids = tuple(ids)
    if not ids:
        return " AND 1 = 0", ()
    return f" AND {column} IN ({','.join('?' * len(ids))})", ids


def _candidate(conn, key: str, spec: str, lane: str) -> int | None:
    """The candidates row a result row belongs to, through the stored mapping."""
    from harness import candidates as C
    from harness import memory_store as ms
    if spec:
        return C.ensure(conn, ms._legacy_spec(spec), key=key, lane=lane, commit=False)
    rows = conn.execute("SELECT id, spec FROM candidates WHERE receipt_key = ?",
                        (key,)).fetchall()
    if not rows:
        return None
    # A spec without options is the candidate; `,temperature=0` is a variant.
    best = min(rows, key=lambda r: (r["spec"] != key, "," in r["spec"], r["id"]))
    return best["id"]


def _stamped(conn, cid, key: str) -> int | None:
    """The candidate a row says it ran as, if this store's row agrees. #429."""
    if cid is None:
        return None
    got = conn.execute("SELECT receipt_key FROM candidates WHERE id = ?",
                       (int(cid),)).fetchone()
    return int(cid) if got and got["receipt_key"] == key else None


def run_dir(key: str) -> Path:
    """The directory a stored run's path names."""
    from harness import paths
    p = Path(key)
    return p if p.is_absolute() else paths.runs() / p


#: Suffixes a lane-less legacy row's value is a media file by.
_MEDIA_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".wav", ".mp3", ".flac",
                   ".mp4", ".mov", ".webm"}


def _is_file(v: str) -> bool:
    """An absolute path to a file; a relative answer is text, not cwd. #463."""
    try:
        return Path(v).is_absolute() and Path(v).is_file()
    except (OSError, ValueError):
        return False


def split_legacy(value, lane: str, where: Path | None, candidate: str,
                 case_id: str) -> tuple[str | None, str | None, str]:
    """(output, artifact_path, kind) for a pre-#463 `artifact` value.

    The only place a path is told from text; kind is path, text or none.
    """
    from evals.core import MEDIA_MODALITIES, MODALITIES, artifact_name
    if value is None or value == "":
        return None, None, "none"
    v = str(value)
    stem = artifact_name(candidate, case_id, "")
    if "\n" not in v and len(v) < 1024 and (
            lane in MEDIA_MODALITIES or _is_file(v)
            or Path(v).name.startswith(stem + ".")
            or (lane not in MODALITIES
                and Path(v).suffix.lower() in _MEDIA_SUFFIXES)):
        return None, v, "path"
    hits = (sorted(where.glob(glob.escape(stem) + ".*"))
            if where is not None and where.is_dir() else [])
    return v, (str(hits[0]) if hits else None), "text"


def row_fields(r: dict, lane: str, where: Path | None, candidate: str) -> tuple:
    """(output, artifact_path) of a receipt row, old or new shape."""
    if "output" in r or "artifact_path" in r:
        return r.get("output"), r.get("artifact_path")
    output, art, _ = split_legacy(r.get("artifact"), lane, where, candidate,
                                  str(r.get("case_id") or ""))
    return output, art


def split_artifacts(conn) -> dict:
    """Fill results.output and artifact_path from the old artifact column. #463.

    Counts per lane: path, text, none, and text rows whose file was found in
    the run dir (resolved) or not (missing).
    """
    from harness import memory_store as ms
    counts: dict[str, dict] = {}
    if "artifact" not in ms._columns(conn, "results"):
        return counts
    dirs: dict[str, Path] = {}
    for r in conn.execute(
            "SELECT x.id, x.candidate, x.case_id, x.artifact, r.lane, r.path "
            "FROM results x JOIN runs r ON r.id = x.run_id").fetchall():
        where = dirs.setdefault(r["path"], run_dir(r["path"]))
        output, art, kind = split_legacy(r["artifact"], r["lane"] or "", where,
                                         r["candidate"], r["case_id"])
        c = counts.setdefault(r["lane"] or "", {"path": 0, "text": 0, "none": 0,
                                                "resolved": 0, "missing": 0})
        c[kind] += 1
        if kind == "text":
            c["resolved" if art else "missing"] += 1
        conn.execute("UPDATE results SET output = ?, artifact_path = ? "
                     "WHERE id = ?", (output, art, r["id"]))
    return counts


#: The first-token timings a row may carry, all seconds or None. #468.
FIRST_TOKEN = ("ttft_s", "first_reasoning_s", "prefill_s")


def _seconds(value) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def record(conn, path, data: dict, *, at: float | None = None, commit: bool = True) -> int | None:
    """Store one receipt (the results.json shape) as a run and its rows.

    Idempotent by path: recording the same run again replaces its rows and
    keeps its id, so verdicts that cite it stay linked. None when `data` is
    not an eval receipt (no case rows).
    """
    from evals.core import as_graded
    rows = [r for r in (data.get("rows") or [])
            if isinstance(r, dict) and "case_id" in r and "passed" in r]
    if not rows:
        return None
    receipt = data.get("receipt") or {}
    env = data.get("environment") or {}
    specs = data.get("specs") or {}
    lane = str(receipt.get("modality") or "").strip().lower()
    key = path_key(path)
    when = at if at is not None else _epoch(data.get("generated"))
    if env.get("client"):
        machine_for(conn, env["client"])
    values = (lane, str(receipt.get("tier") or MEASURE),
              machine_for(conn, env), when, int(receipt.get("repeat") or 1),
              str(receipt.get("cases_digest") or ""), json.dumps(receipt),
              json.dumps(env), json.dumps(specs),
              str(receipt.get("split") or ""),
              str(receipt.get("split_version") or ""))
    conn.execute(
        "INSERT OR IGNORE INTO runs (path, lane, tier, machine_id, "
        "generated_at, repeat_count, cases_digest, receipt, environment, "
        "specs, split, split_version, recorded_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (key, *values, time.time()))
    conn.execute(
        "UPDATE runs SET lane = ?, tier = ?, machine_id = ?, generated_at = ?, "
        "repeat_count = ?, cases_digest = ?, receipt = ?, environment = ?, "
        "specs = ?, split = ?, split_version = ? WHERE path = ?", (*values, key))
    run_id = conn.execute("SELECT id FROM runs WHERE path = ?",
                          (key,)).fetchone()["id"]
    conn.execute("DELETE FROM results WHERE run_id = ?", (run_id,))
    ids: dict[str, int | None] = {}
    for seq, r in enumerate(rows):
        name = str(r.get("candidate") or "")
        cid = _stamped(conn, r.get("candidate_id"), name)
        if cid is None and name not in ids:
            ids[name] = _candidate(conn, name, specs.get(name, ""), lane)
        repeat = _split_case(str(r.get("case_id") or ""))[1]
        cls = r.get("failure_class")
        if cls is None and not r.get("passed"):
            # A receipt from before runners set a class: read once, here. #408.
            cls = reasons.legacy_class(str(r.get("detail") or ""),
                                       specs.get(name, ""))
        output, art = row_fields(r, lane, run_dir(key), name)
        conn.execute(
            "INSERT INTO results (run_id, seq, candidate_id, candidate, "
            "case_id, repeat_index, passed, seconds, peak_kb, detail, metrics, "
            "warnings, output, artifact_path, failure_class, hit_limit, "
            "ttft_s, first_reasoning_s, prefill_s, cold, attempts) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, seq, cid if cid is not None else ids[name], name,
             str(r.get("case_id") or ""), repeat,
             1 if r.get("passed") else 0, float(r.get("seconds") or 0.0),
             int(r.get("peak_kb") or 0), str(r.get("detail") or ""),
             json.dumps(as_graded(lane, cls or "", r.get("metrics"))),
             json.dumps(r.get("warnings") or []),
             None if output is None else str(output),
             None if art is None else str(art),
             cls or "", str(r.get("limit") or ""),
             *(_seconds(r.get(k)) for k in FIRST_TOKEN),
             None if r.get("cold") is None else int(bool(r["cold"])),
             json.dumps(r.get("attempts") or [])))
    if commit:
        conn.commit()
    return run_id


def grade_cut_rows(conn) -> int:
    """Give every stored reply that failed before grading its lane's graded-failure metrics; the rows changed. #1113, #1302."""
    from evals.core import GRADED_FAILURE, as_graded
    lanes, never = tuple(GRADED_FAILURE), reasons.NEVER_RAN
    if not lanes:
        return 0
    got = conn.execute(
        "SELECT x.id, x.metrics, x.failure_class, r.lane FROM results x JOIN runs r ON r.id = x.run_id "
        f"WHERE x.passed = 0 AND r.lane IN ({','.join('?' * len(lanes))}) AND x.failure_class <> '' "
        f"AND x.failure_class NOT IN ({','.join('?' * len(never))})", (*lanes, *never)).fetchall()
    changed = 0
    for r in got:
        before = json.loads(r["metrics"] or "{}")
        after = as_graded(r["lane"], r["failure_class"], before)
        if after != before:
            conn.execute("UPDATE results SET metrics = ? WHERE id = ?", (json.dumps(after), r["id"]))
            changed += 1
    conn.commit()
    return changed


def class_cut_calls(conn) -> int:
    """Class a stored agent row crashed on llama-server's 500 for a call the reply budget cut as that budget; the rows changed. #1547."""
    from harness import completion, knobs
    got = conn.execute(
        "SELECT x.id, x.detail, r.receipt FROM results x JOIN runs r ON r.id = x.run_id "
        "WHERE x.passed = 0 AND r.lane IN ('agent', 'craft') AND x.failure_class IN ('', ?) "
        "AND x.detail LIKE '%tool call arguments%'", (reasons.CRASHED,)).fetchall()
    changed = 0
    for r in got:
        if not reasons.CUT_TOOL_CALL.search(r["detail"] or ""):
            continue
        asked = (json.loads(r["receipt"] or "{}") or {}).get("max_tokens") or completion.budget("agent")
        conn.execute("UPDATE results SET failure_class = ?, hit_limit = ? WHERE id = ?",
                     (reasons.TOKEN_BUDGET_EXHAUSTED, knobs.limit("max_tokens.agent", int(asked), "tokens"), r["id"]))
        changed += 1
    conn.commit()
    return changed


def stamp_claims_strata(conn) -> int:
    """Stamp a stored claims row's stratum from a row of its own run on its case, and count a bad reply as a missed empty; the rows changed. #792."""
    from evals.core import claims_stratum
    from harness.checks import claims as claims_check
    got = [(r["id"], (r["run_id"], r["case_id"]), json.loads(r["metrics"] or "{}")) for r in conn.execute(
        "SELECT x.id, x.run_id, x.case_id, x.metrics FROM results x JOIN runs r ON r.id = x.run_id "
        "WHERE r.lane = 'claims' ORDER BY x.id").fetchall()]
    known: dict[tuple, set] = {}
    for _, key, metrics in got:
        if (s := claims_stratum(metrics)) is not None:
            known.setdefault(key, set()).add(s)
    changed = 0
    for rid, key, before in got:
        after = dict(before)
        if claims_stratum(after) is None and len(known.get(key, ())) == 1:
            after[claims_check.STRATUM] = next(iter(known[key]))
        if claims_stratum(after) == 1 and after.get("claims_schema_valid") == 0 and "claims_empty_cases" not in after:
            after.update(claims_check.empty_missed())
        if after != before:
            conn.execute("UPDATE results SET metrics = ? WHERE id = ?", (json.dumps(after), rid))
            changed += 1
    conn.commit()
    return changed


def client_machine_id(conn, run_id: int) -> int | None:
    """The machine that ran evals.run when another one served the run; None when they were one. #697."""
    got = conn.execute("SELECT environment FROM runs WHERE id = ?", (run_id,)).fetchone()
    try:
        env = json.loads((got and got["environment"]) or "{}")
    except ValueError:
        return None
    client = env.get("client") if isinstance(env, dict) else None
    if not isinstance(client, dict):
        return None
    from harness import machine
    fp = machine.fingerprint(*(str(client.get(k) or "") for k in ("hw_model", "os", "arch", "host")))
    row = conn.execute("SELECT id FROM machines WHERE fingerprint = ?", (fp,)).fetchone()
    return int(row["id"]) if row else None


def get(conn, run_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return dict(row) if row else None


def at(conn, path) -> dict | None:
    """The run stored for the directory a caller named, or None."""
    row = conn.execute("SELECT * FROM runs WHERE path = ?",
                       (path_key(path),)).fetchone()
    return dict(row) if row else None


def rows(conn, run_id: int, candidate_id: int | None = None) -> list[dict]:
    """A run's result rows in the order they ran, as results.json held them."""
    sql = "SELECT * FROM results WHERE run_id = ?"
    args: tuple = (run_id,)
    if candidate_id is not None:
        sql += " AND candidate_id = ?"
        args += (candidate_id,)
    out = []
    for r in conn.execute(sql + " ORDER BY seq", args).fetchall():
        out.append({"case_id": r["case_id"], "candidate": r["candidate"],
                    "passed": bool(r["passed"]), "seconds": r["seconds"],
                    "peak_kb": r["peak_kb"], "detail": r["detail"],
                    "output": r["output"], "artifact_path": r["artifact_path"],
                    "warnings": json.loads(r["warnings"] or "[]"),
                    "metrics": json.loads(r["metrics"] or "{}"),
                    "failure_class": r["failure_class"], "limit": r["hit_limit"],
                    "candidate_id": r["candidate_id"],
                    **{k: r[k] for k in FIRST_TOKEN},
                    "cold": None if r["cold"] is None else bool(r["cold"]),
                    "attempts": json.loads(r["attempts"] or "[]")})
    return out


def summarize(result_rows: list[dict]) -> dict:
    """The per-candidate summary, computed from stored rows."""
    from evals.core import Result, summarize as roll_up
    return roll_up([Result(case_id=r["case_id"], candidate=r["candidate"],
                           passed=r["passed"], seconds=r["seconds"],
                           peak_kb=r["peak_kb"], detail=r["detail"],
                           output=r.get("output"),
                           artifact_path=r.get("artifact_path"),
                           warnings=r["warnings"],
                           metrics=r["metrics"],
                           failure_class=r.get("failure_class") or "",
                           limit=r.get("limit") or "",
                           attempts=r.get("attempts") or [],
                           **{k: r.get(k) for k in (*FIRST_TOKEN, "cold")})
                    for r in result_rows])


def receipt(conn, run) -> dict | None:
    """A stored run in the results.json shape: receipt, specs, summary, rows."""
    run = get(conn, run) if isinstance(run, int) else run
    if not run:
        return None
    got = rows(conn, run["id"])
    generated = (time.strftime("%Y-%m-%dT%H:%M:%S",
                               time.localtime(run["generated_at"]))
                 if run["generated_at"] is not None else "")
    return {"run_id": run["id"], "path": run["path"], "generated": generated,
            "environment": json.loads(run["environment"] or "{}"),
            "receipt": json.loads(run["receipt"] or "{}"),
            "specs": json.loads(run["specs"] or "{}"),
            "summary": summarize(got), "rows": got}


def receipt_at(conn, path) -> dict | None:
    """The stored receipt for the directory a caller named, or None."""
    return receipt(conn, at(conn, path))


def find(conn, *, lane: str = "", tier: str = "", machines=None,
         candidate_id=None) -> list[dict]:
    """Stored runs, newest first by the time the receipt says it ran."""
    sql = "SELECT r.* FROM runs r WHERE 1 = 1"
    args: list = []
    if lane:
        sql += " AND r.lane = ?"
        args.append(lane)
    if tier:
        sql += " AND r.tier = ?"
        args.append(tier)
    if machines is not None:
        clause, ids = _in("r.machine_id", machines)
        sql += clause
        args.extend(ids)
    if candidate_id is not None:
        sql += (" AND EXISTS (SELECT 1 FROM results x WHERE x.run_id = r.id "
                "AND x.candidate_id = ?)")
        args.append(candidate_id)
    sql += " ORDER BY COALESCE(r.generated_at, 0) DESC, r.id DESC"
    return [dict(r) for r in conn.execute(sql, tuple(args)).fetchall()]


def newest(conn, **where) -> dict | None:
    got = find(conn, **where)
    return got[0] if got else None


def row_for(conn, run_id: int, candidate_id: int) -> dict:
    """One candidate's summary row in one run, by candidate id; {} if absent."""
    mine = rows(conn, run_id, candidate_id)
    if not mine:
        return {}
    key, row = next(iter(summarize(mine).items()))
    return {**row, "candidate": key, "run_id": run_id}


def age_days(run: dict | None, now: float | None = None) -> float | None:
    if not run or run.get("generated_at") is None:
        return None
    return max(0.0, ((now or time.time()) - run["generated_at"]) / 86400.0)


def lanes(conn) -> set[str]:
    """Lanes with at least one stored result row."""
    return {r["lane"] for r in conn.execute(
        "SELECT DISTINCT r.lane FROM runs r JOIN results x ON x.run_id = r.id "
        "WHERE r.lane != ''").fetchall()}


def keys(conn) -> set[str]:
    """Every receipt key any stored run measured."""
    return {r["candidate"] for r in conn.execute(
        "SELECT DISTINCT candidate FROM results").fetchall()}


def keys_in(conn, run_id: int) -> set[str]:
    return {r["candidate"] for r in conn.execute(
        "SELECT DISTINCT candidate FROM results WHERE run_id = ?",
        (run_id,)).fetchall()}


def first_seen(conn) -> list[dict]:
    """Per (lane, receipt key), the earliest time a stored run measured it."""
    return [dict(r) for r in conn.execute(
        "SELECT r.lane, x.candidate, MIN(r.generated_at) AS at FROM results x "
        "JOIN runs r ON r.id = x.run_id WHERE r.generated_at IS NOT NULL "
        "GROUP BY r.lane, x.candidate").fetchall()]


def peak_kb(conn, key: str, machines=None) -> int:
    """The largest peak any stored row measured under a receipt key."""
    sql = ("SELECT MAX(x.peak_kb) AS m FROM results x JOIN runs r "
           "ON r.id = x.run_id WHERE x.candidate = ?")
    args: tuple = (key,)
    if machines is not None:
        clause, ids = _in("r.machine_id", machines)
        sql += clause
        args += ids
    got = conn.execute(sql, args).fetchone()
    return int(got["m"] or 0) if got else 0


def summaries(conn, *, tier: str = MEASURE, lane: str = ""):
    """(run, summary) for every stored run of a tier, newest first."""
    for run in find(conn, tier=tier, lane=lane):
        got = rows(conn, run["id"])
        if got:
            yield run, summarize(got), got


def _unspecified_keys(receipts) -> set[str]:
    """Receipt keys some row ran under that its receipt's specs map does not name."""
    out = set()
    for data in receipts:
        specs = data.get("specs") or {}
        for r in data.get("rows") or []:
            if isinstance(r, dict) and r.get("candidate") and r["candidate"] not in specs:
                out.add(str(r["candidate"]))
    return out


def _seed_typed(conn, keys: set[str]) -> None:
    """A typed default, of any platform, that the imported rows name by key. #516."""
    from harness import candidates as C
    from harness import screen, winners
    for lane, names in sorted(winners.typed_anywhere().items()) if keys else ():
        for name in names:
            try:
                spec = screen.candidate_for(lane, name, conn=conn) or name
                if C.key_of(spec) in keys:
                    C.ensure(conn, spec, lane=lane)
            except Exception:  # noqa: BLE001
                pass


def backfill(conn, root=None) -> dict:
    """Import every runs/**/results.json once; idempotent. Reads files only.

    Returns counts, and lists what could not be recorded rather than
    guessing at it.
    """
    from harness import memory_store as ms
    from harness import paths

    counts = {"runs": 0, "results": 0, "unlinked_results": 0,
              "not_eval_receipts": [], "unreadable": [], "no_receipt": [],
              "verdicts_linked": 0}
    root = Path(root) if root is not None else paths.runs()
    found = sorted(root.rglob("results.json")) if root.is_dir() else []
    loaded = []
    for f in found:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            counts["unreadable"].append(f.parent.relative_to(root).as_posix())
            continue
        loaded.append((f, data if isinstance(data, dict) else {}))
    _seed_typed(conn, _unspecified_keys(data for _, data in loaded))
    for f, data in loaded:
        run_id = record(conn, f.parent, data)
        if run_id is None:
            counts["not_eval_receipts"].append(f.parent.relative_to(root).as_posix())
            continue
        counts["runs"] += 1
    if root.is_dir():
        have = {Path(str(f.parent)).resolve() for f in found}
        for d in sorted(p for p in root.iterdir() if p.is_dir()):
            if d.resolve() not in have and not any(
                    h.is_relative_to(d.resolve()) for h in have):
                counts["no_receipt"].append(d.name)
    counts["results"] = conn.execute(
        "SELECT COUNT(*) AS n FROM results").fetchone()["n"]
    counts["unlinked_results"] = conn.execute(
        "SELECT COUNT(*) AS n FROM results WHERE candidate_id IS NULL"
    ).fetchone()["n"]
    for v in conn.execute("SELECT id, run_path FROM verdicts WHERE "
                          "run_path != '' AND run_id IS NULL").fetchall():
        for where in ms.resolved_run_paths(v["run_path"]):
            run = at(conn, where)
            if run:
                conn.execute("UPDATE verdicts SET run_id = ? WHERE id = ?",
                             (run["id"], v["id"]))
                counts["verdicts_linked"] += 1
                break
    conn.commit()
    return counts


def for_job(conn, job_id: int) -> dict | None:
    """The run a queued job stored; a retried job's newest run is its latest attempt. #636."""
    row = conn.execute("SELECT * FROM runs WHERE job_id = ? ORDER BY id DESC LIMIT 1",
                       (int(job_id),)).fetchone()
    return dict(row) if row else None
