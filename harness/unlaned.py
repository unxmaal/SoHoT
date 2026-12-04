"""Where a queued proposal no lane names goes: a lane, or a recorded reason none applies (#2254)."""
from __future__ import annotations

import json
import re

from harness import lanes

#: lane_source of a row with no lane because none applies; the word after it says which. Never a lane, so nothing reads it as one.
NONE = "none:"
TOOL, SERVING, TRAINING, GENERAL, ATTACHMENT, TASK, UNTYPED = (
    "tool", "serving", "training", "general", "attachment", "task", "untyped")
REASONS = {
    TOOL: "a tool or library, not a model: an engine entry is the decision, not a lane (rank.tools_wanted)",
    SERVING: "a serving system or runtime: it changes how a model is run, which no lane's cases ask",
    TRAINING: "a trainer or fine-tuner: this harness measures models and does not train them",
    GENERAL: "a general technique with no lane's task in it",
    ATTACHMENT: "an adapter or add-on to a model, with no engine that loads it",
    TASK: "its card names a task no lane measures (the lanes-wanted groups count it)",
    UNTYPED: "its card names no task and nothing else says what it does",
}
#: lane_source of a text model whose own name says it, when its card names no task.
NAMED = "name"

_RUNTIME = re.compile(r"\b(inference|runtime|engine|framework|sdk|backend|plugin|containers?|bindings|ffi|"
                     r"runs?\s+(?:llms?|models?|open))\b", re.I)
_TRAINING = re.compile(r"\b(train\w*|fine-?tun\w*|optimi[sz]ers?)\b", re.I)
_TEXT_FAMILY = re.compile(r"^(qwen\d|llama-?\d|mistral|ministral|devstral|phi-?\d|gemma-?\d|deepseek-[vr]\d)", re.I)
_TEXT_TASKS = ("", "text-generation")


def settled(row) -> bool:
    """Whether `row` has no lane and says why."""
    return str(row.get("lane_source") or "").startswith(NONE)


def reason(row) -> str:
    """The sentence a settled row's lane_source stands for, or "" for one that is not."""
    return REASONS.get(str(row.get("lane_source") or "").removeprefix(NONE), "") if settled(row) else ""


def _card(row) -> dict:
    try:
        tags = json.loads(row.get("card_tags") or "[]")
    except ValueError:
        tags = []
    return {"pipeline_tag": row.get("hf_task") or "", "tags": tags, "id": row.get("name") or "",
            "model_type": row.get("model_type") or "", "library_name": row.get("library") or ""}


def _tool(row) -> str:
    """The class of a GitHub tool: a serving system, a general technique, or a plain tool."""
    text = f"{row.get('name') or ''} {row.get('description') or ''}"
    if _RUNTIME.search(text) or lanes.technique_route(row.get("name"), row.get("description")) == lanes.SERVING:
        return SERVING
    if _TRAINING.search(text):
        return TRAINING
    return GENERAL if lanes.technique_route(row.get("name"), row.get("description")) == lanes.GENERAL else TOOL


def _model(row) -> tuple[str, str]:
    """(lane, lane_source) for a registry model: what its card says, else its name's family, else why none."""
    from harness import inspect as ins
    card = _card(row)
    lane, source = ins.lane_and_source(card)
    if lane:
        return lane, source
    tail = card["id"].rpartition("/")[2]
    words = set(re.split(r"[-_./\s]+", tail.lower()))
    if (not row.get("attaches_to") and card["pipeline_tag"].lower() in _TEXT_TASKS
            and _TEXT_FAMILY.match(tail) and not words & ins.NOT_TEXT_PARENT):
        return "code", NAMED
    if row.get("attaches_to"):
        return "", NONE + ATTACHMENT
    return "", NONE + (TASK if card["pipeline_tag"] else UNTYPED)


def route(row) -> tuple[str, str]:
    """(lane, lane_source) a laneless row goes to; an empty lane carries the reason its source names."""
    if (row.get("registry") or "") == "github":
        return "", NONE + _tool(row)
    return _model(row)


def queued(conn) -> list[dict]:
    """The queued proposals carrying no lane, with the card facts route() reads."""
    return [dict(r) for r in conn.execute(
        "SELECT name, registry, kind, description, hf_task, library, card_tags, model_type, attaches_to, lane, "
        "lane_source FROM proposals WHERE state = 'queued' AND lane = '' ORDER BY id")]


def open_rows(rows) -> list[dict]:
    """Of `rows`, the queued laneless ones that carry neither a lane nor a reason."""
    return [r for r in rows if not lanes.canonical(r.get("lane")) and not settled(r)]


def apply(conn) -> list[dict]:
    """Give every queued laneless row a lane or a recorded reason; a row whose answer moved is reported, a second pass moves none."""
    from harness import memory_store as ms
    moved = []
    for row in queued(conn):
        lane, source = route(row)
        if lane:
            ms.set_lane(conn, row["name"], lane, source=source)
        elif source != row["lane_source"]:
            conn.execute("UPDATE proposals SET lane_source = ? WHERE name = ? AND lane = ''", (source, row["name"]))
        else:
            continue
        moved.append({"name": row["name"], "lane": lane, "source": source, "was": row["lane_source"]})
    return moved


def census(conn) -> dict:
    """The queued laneless rows by what became of them: {"open": n, "by": {lane or reason: n}}."""
    by: dict[str, int] = {}
    for row in queued(conn):
        lane, source = route(row)
        key = lane or source
        by[key] = by.get(key, 0) + 1
    return {"open": len(open_rows(queued(conn))), "by": dict(sorted(by.items(), key=lambda kv: -kv[1]))}
