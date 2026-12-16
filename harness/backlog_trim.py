"""The code lane's measure backlog: which screened candidates are kept out of a code measurement, and why, as data (#2471)."""
from __future__ import annotations

import re

from harness import cuts
from harness import memory_store as ms

LANE = "code"
#: Names never dropped, by hand: the owner overrides the rule by listing one here.
KEEP: frozenset = frozenset()
#: Billions of parameters under which a candidate cannot plausibly beat the code incumbent.
MIN_PARAMS_B = 4.0
#: Weights under this many GB are too small whatever the name claims: a 1-bit 8B is 1.2 GB.
MIN_GB = 1.5
#: A newer generation supersedes an older one at no less than this share of its parameters.
SAME_SIZE = 0.85

NOT_CODE, TOO_SMALL, UNCENSORED_COPY, DUPLICATE_QUANT, SUPERSEDED = (
    "not_code", "too_small", "uncensored_copy", "duplicate_quant", "superseded")

#: Why a candidate is dropped, as data; the verdict detail names one of these.
DROPS = {
    NOT_CODE: "a vision, video, medical, title or chat-persona specialist, not a code model",
    TOO_SMALL: "under the parameter or weight-size floor",
    UNCENSORED_COPY: "an uncensored or abliterated copy of a base that is queued or measured",
    DUPLICATE_QUANT: "the same base and size as a queued repo from a preferred uploader",
    SUPERSEDED: "a newer generation of the same family at the same size or larger is queued or measured",
}

NOT_CODE_TASKS = {"video-text-to-text", "feature-extraction", "text-to-image", "text-to-video", "image-to-text",
                  "automatic-speech-recognition", "text-to-speech", "audio-to-audio", "image-classification"}
NOT_CODE_TAGS = {"medical", "roleplay", "character", "video-understanding", "title-generation", "chat-titles", "sillytavern"}
NOT_CODE_WORDS = {"vl", "vtg", "huatuo", "title", "humanlike", "persona", "roleplay"}
UNCENSORED = re.compile(r"uncensored|oblitera|ablitera|crack|heretic|jang")
UNCENSORED_TAGS = {"uncensored", "abliterated", "obliterated"}
#: Uploaders that repackage someone else's weights; an original uploader is kept over them.
QUANTIZERS = {"bartowski", "mradermacher", "unsloth", "mlx-community", "lmstudio-community", "thebloke"}
NOISE = {"gguf", "mlx", "4bit", "8bit", "bf16", "fp8", "it", "instruct", "qat", "i1", "imatrix", "safetensors"}

_SIZE = re.compile(r"(?<![a-z0-9.])e?(\d+(?:\.\d+)?)([bm])(?![a-z])")
_GEN = re.compile(r"[-_]?(\d(?:\.\d)?)(?![\d]|[bm](?![a-z]))")


def basename(name: str) -> str:
    """The repo's name without its uploader, lower case, a doubled prefix (Qwen_Qwen3.5) collapsed."""
    base = name.rsplit("/", 1)[-1].lower()
    head, _, rest = base.partition("_")
    return rest if rest and re.match(re.escape(head) + r"[-_.\d]", rest) else base


def uploader(name: str) -> str:
    return name.split("/", 1)[0].lower() if "/" in name else ""


def params_b(name: str) -> float | None:
    """Billions of parameters from the name (the first size in it, 350M = 0.35), or None."""
    m = _SIZE.search(basename(name))
    if not m:
        return None
    return float(m.group(1)) / (1000.0 if m.group(2) == "m" else 1.0)


def family(name: str) -> tuple[str, tuple[int, ...] | None]:
    """(first word of the name, its generation as the number right after it, or None): qwen3.5 -> ('qwen', (3, 5))."""
    base = basename(name)
    m = re.match(r"[a-z]+", base)
    if not m:
        return "", None
    g = _GEN.match(base, m.end())
    return m.group(0), tuple(int(x) for x in g.group(1).split(".")) if g else None


def variant(name: str) -> frozenset:
    """The words that make a repo a different release of its base: the name less its family word, sizes and packaging."""
    words = [w for w in re.split(r"[-_\s]+", basename(name)) if w][1:]
    return frozenset(w for w in words if w not in NOISE and not re.fullmatch(r"[ae]?\d+(?:\.\d+)?[bm]?", w))


def _words(name: str) -> set:
    return set(re.split(r"[-_./\s]+", name.lower()))


def _tags(row: dict) -> set:
    import json
    try:
        return {str(t).lower() for t in json.loads(row.get("card_tags") or "[]")}
    except ValueError:
        return set()


def _marked(row: dict) -> bool:
    return bool(UNCENSORED.search(row["name"].lower()) or _tags(row) & UNCENSORED_TAGS)


def _alone(row: dict) -> str:
    """The reasons that need only the row itself, or ''."""
    if (row.get("hf_task") or "") in NOT_CODE_TASKS or _tags(row) & NOT_CODE_TAGS or _words(row["name"]) & NOT_CODE_WORDS:
        return NOT_CODE
    p, size = params_b(row["name"]), float(row.get("size_bytes") or 0) / 1e9
    if (p is not None and p < MIN_PARAMS_B) or (0 < size < MIN_GB):
        return TOO_SMALL
    return ""


def _rank(row: dict) -> tuple:
    """Which of two repos of one base to keep: the original uploader, then GGUF, then by name."""
    n = row["name"]
    return (uploader(n) in QUANTIZERS, "gguf" not in n.lower(), n)


def decide(rows: list[dict], measured: list[dict]) -> dict[str, tuple[str, str]]:
    """{name: (reason, why)} for each row of the code lane the rule drops; `rows` are survivors, `measured` code-lane rows already measured.

    A method spec (best-of:, plan:, deepen:, t-*:) is never dropped, and a row is dropped only for a peer that is itself kept.
    """
    from harness import methods
    mine = [r for r in rows if r.get("lane") == LANE and not methods.is_method(r["name"])]
    out: dict[str, tuple[str, str]] = {}
    for r in mine:
        why = _alone(r)
        if why:
            out[r["name"]] = (why, DROPS[why])
    peers = [r for r in mine + [m for m in measured if m["name"] not in {x["name"] for x in mine}] if r["name"] not in out]
    for r in mine:
        fam = family(r["name"])
        if r["name"] in out or not _marked(r):
            continue
        bases = [p for p in peers if not _marked(p) and family(p["name"]) == fam and fam[1] is not None]
        base = min(bases, key=lambda p: abs((params_b(p["name"]) or 0) - (params_b(r["name"]) or 0)), default=None)
        if base:
            out[r["name"]] = (UNCENSORED_COPY, f"{DROPS[UNCENSORED_COPY]}: {base['name']}")
    kept = [r for r in mine if r["name"] not in out]
    for r in sorted(kept, key=_rank):
        same = [p for p in kept if p is not r and p["name"] not in out and uploader(p["name"]) != uploader(r["name"])
                and (family(p["name"]), params_b(p["name"]), variant(p["name"])) == (family(r["name"]), params_b(r["name"]), variant(r["name"]))
                and params_b(r["name"]) is not None and _rank(p) < _rank(r)]
        if same:
            out[r["name"]] = (DUPLICATE_QUANT, f"{DROPS[DUPLICATE_QUANT]}: {same[0]['name']}")
    live = [r for r in peers if r["name"] not in out]
    for r in mine:
        fam, p = family(r["name"]), params_b(r["name"])
        if r["name"] in out or fam[1] is None or p is None:
            continue
        newer = max((q for q in live if family(q["name"])[0] == fam[0] and (family(q["name"])[1] or ()) > fam[1]
                     and (params_b(q["name"]) or 0) >= p * SAME_SIZE), key=lambda q: family(q["name"])[1], default=None)
        if newer:
            out[r["name"]] = (SUPERSEDED, f"{DROPS[SUPERSEDED]}: {newer['name']}")
    return out


def facts(conn) -> dict[str, dict]:
    """Every screened or measured code-lane proposal's card facts, by name."""
    cur = conn.execute("SELECT name, lane, state, size_bytes, hf_task, card_tags FROM proposals "
                       "WHERE lane = ? AND state IN ('screened', 'measured')", (LANE,))
    return {r["name"]: dict(r) for r in cur.fetchall()}


def dropped(conn, rows: list[dict]) -> dict[str, tuple[str, str]]:
    """{name: (reason, why)} of the survivors `rows` this rule keeps out of the code lane's measurement; other lanes still see them."""
    if not any(r.get("lane") == LANE for r in rows):
        return {}
    known = facts(conn)
    full = [{**known.get(r["name"], {}), **r} for r in rows]
    measured = [v for v in known.values() if v["state"] == "measured"]
    return {n: d for n, d in decide(full, measured).items() if n not in KEEP}


def code_lanes(conn) -> frozenset[str]:
    """The lanes that measure the code lane's model: the lane, the lanes following it, and each text-served lane whose incumbent is its incumbent."""
    from harness import lanes, rank
    now = rank.incumbents(conn)
    mine = now.get(LANE)
    same = {w for w in lanes.TEXT_SERVED if mine and now.get(w) == mine}
    return frozenset({LANE, *lanes.followers(LANE), *same})


def keep(conn, rows: list[dict], lane_of, survivors: list[dict] | None = None) -> list[dict]:
    """`rows` without the ones this rule drops that `lane_of` would measure in a lane on the code lane's model; a row measured in another lane stays.

    The drops are judged against all the `survivors` (default `rows`), so a lane's own scope never changes them.
    """
    gone = dropped(conn, rows if survivors is None else survivors)
    if not gone:
        return rows
    shared = code_lanes(conn)
    return [r for r in rows if r["name"] not in gone or lane_of(r) not in shared]


def record(conn) -> dict[str, tuple[str, str]]:
    """Say each drop once as a cut naming its reason and the knob that bound, leaving the proposal's state alone; what it dropped."""
    gone = dropped(conn, ms.survivors(conn, limit=1_000_000))
    for name, (why, detail) in gone.items():
        _cut(conn, name, why, f"{name}: {why}: {detail}")
    return gone


def _cut(conn, name: str, why: str, what: str) -> None:
    """The knob that bound, said where a limit's cut is read, once per drop."""
    if conn.execute(f"SELECT 1 FROM {cuts.TABLE} WHERE what = ? LIMIT 1", (what[:500],)).fetchone():
        return
    if why == SUPERSEDED:
        cuts.cut("backlog_same_size", what, conn=conn)
    elif (params_b(name) or MIN_PARAMS_B) < MIN_PARAMS_B:
        cuts.cut("backlog_min_params_b", what, conn=conn)
    elif why == TOO_SMALL:
        cuts.cut("backlog_min_gb", what, conn=conn)
