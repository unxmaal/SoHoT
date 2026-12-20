"""The router sizes a GGUF's context from the lane's cases and leaves room for CPU-class jobs. #2243."""
import pytest

from evals import core
from harness import completion, context, downloads, memory
from harness import memory_store as ms
from tests.test_context import GIB, QWEN3_4B, write_gguf

#: A 9B-class dense model: trained far past any case, 32768 B/token of KV.
BIG_TRAINED = {**QWEN3_4B, "qwen3.context_length": 1048576}


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "total_gb", lambda: float(context.KV_MAX_RAM_GB))
    monkeypatch.setattr(context, "coresident_bytes", lambda conn: 0)
    monkeypatch.setattr(context, "_NEED", {})
    d = tmp_path / "gguf"
    d.mkdir()
    monkeypatch.setenv("LLAMACPP_MODELS_DIR", str(d))
    return d


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def _gguf(conn, tmp_path, stem, lane, meta=BIG_TRAINED):
    p = tmp_path / "gguf" / f"{stem}.gguf"
    write_gguf(p, meta)
    row = downloads.record(conn, "org/m", downloads.GGUF, p, file=p.name)
    pid = conn.execute("INSERT INTO proposals (name, lane, first_seen, last_seen) VALUES (?, ?, 0, 0)",
                       (f"org/{stem}", lane)).lastrowid
    conn.execute("UPDATE downloads SET proposal_id = ? WHERE id = ?", (pid, row["id"]))
    return p


def _longest(lane):
    return max(int(c.params.get("pad_tokens") or 0) + (len(c.prompt) + len(c.context)) // 4
               for c in core.load_suite(lane=lane))


def test_a_code_lane_context_is_bounded_by_its_cases_not_the_trained_context(conn, tmp_path):
    _gguf(conn, tmp_path, "Nine", "code")
    got = context.plan(conn, budget=200 * GIB, slots=4, kv_cap=200 * GIB)[0]
    slot = got["ctx"] // got["slots"]
    reply = max(completion.budget("code"), *completion.ladder("code"))
    assert slot >= (_longest("code") + reply)
    assert slot <= 2 * (max(_longest("agent"), _longest("code")) + reply)
    assert got["ctx"] < 4 * 1048576 // 4
    assert got["why"].startswith("cases:")


def test_the_agent_lane_bound_covers_its_32k_pasted_repo(conn, tmp_path):
    assert _longest("agent") >= 32000
    reply = max(completion.budget("agent"), *completion.ladder("agent"))
    assert context.lane_need("agent") >= _longest("agent") + reply
    _gguf(conn, tmp_path, "Agentic", "agent")
    got = context.plan(conn, budget=200 * GIB, slots=4, kv_cap=200 * GIB)[0]
    assert got["ctx"] // got["slots"] >= _longest("agent") + reply


def test_a_short_lane_still_leaves_a_text_model_room_for_the_agent_lane(conn, tmp_path):
    _gguf(conn, tmp_path, "Vector", "svg")
    got = context.plan(conn, budget=200 * GIB, slots=4, kv_cap=200 * GIB)[0]
    assert got["ctx"] // got["slots"] >= context.lane_need("agent")


def test_a_model_trained_for_less_than_its_cases_keeps_its_trained_context(conn, tmp_path):
    _gguf(conn, tmp_path, "Small", "code", {**QWEN3_4B, "qwen3.context_length": 16384})
    got = context.plan(conn, budget=60 * GIB, slots=1, kv_cap=60 * GIB)[0]
    assert got["ctx"] == 16384


def test_the_router_budget_leaves_the_cpu_reserve_for_jobs_beside_it(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "ceiling_gb", lambda: 40.0)
    monkeypatch.setattr(memory, "measured_reserve_gb", lambda conn=None: 10.0)
    monkeypatch.setattr(context, "lane_need", lambda lane: 10 ** 8)
    p = _gguf(conn, tmp_path, "Nine", "code")
    per = 147456
    monkeypatch.setattr(context, "CPU_RESERVE_GIB", 0.0)
    free = context.plan(conn, kv_cap=100 * GIB, slots=1, record=False)[0]
    assert context.budget_bytes(conn) == 30 * GIB
    monkeypatch.setattr(context, "CPU_RESERVE_GIB", 5.0)
    held = context.plan(conn, kv_cap=100 * GIB, slots=1, record=False)[0]
    assert context.budget_bytes(conn) == 25 * GIB
    assert free["ctx"] - held["ctx"] == pytest.approx(5 * GIB / per, abs=2048)
    assert p.stat().st_size + held["ctx"] * per <= 25 * GIB


def test_the_default_reserve_is_the_merge_gates_five_gib():
    assert context.CPU_RESERVE_GIB == 5.0


def test_a_plan_records_the_reserve_and_the_case_cut(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(context, "budget_bytes", lambda conn=None: 60 * GIB)
    _gguf(conn, tmp_path, "Nine", "code")
    context.plan(conn, kv_cap=100 * GIB, slots=4)
    got = {r[0] for r in conn.execute("SELECT knob FROM limit_cuts").fetchall()}
    assert {"cpu_reserve_gib", "case_margin"} <= got


def test_ornith_is_not_refused_at_the_live_budget_after_the_reserve(conn, tmp_path, monkeypatch):
    from harness import interactive
    from tests.test_context import ORNITH
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 0)
    monkeypatch.setattr(context, "_weights", lambda p: int(20.2 * GIB))
    _gguf(conn, tmp_path, context.ORNITH_STEM, "code", ORNITH)
    got = context.plan(conn, budget=int(23.0 * GIB), slots=4, kv_cap=100 * GIB)[0]
    need = max(context.lane_need("code"), context.lane_need("agent"))
    assert got["ctx"], got["why"]
    assert need <= got["ctx"] // got["slots"] < context.ORNITH_SLOT_CTX
    assert got["ctx"] * context.kv_bytes_per_token(ORNITH) <= 2.8 * GIB


def test_ornith_keeps_its_slot_context_when_the_cases_ask_for_more(conn, tmp_path, monkeypatch):
    from harness import interactive
    from tests.test_context import ORNITH
    monkeypatch.setattr(interactive, "reserved_bytes", lambda: 0)
    monkeypatch.setattr(context, "_weights", lambda p: int(20.2 * GIB))
    monkeypatch.setattr(context, "lane_need", lambda lane: 10 ** 7)
    _gguf(conn, tmp_path, context.ORNITH_STEM, "code", ORNITH)
    got = context.plan(conn, budget=int(40 * GIB), slots=4, kv_cap=100 * GIB)[0]
    assert got["ctx"] // got["slots"] == context.ORNITH_SLOT_CTX


def test_the_cases_bound_survives_rewording_the_sentence(conn, tmp_path):
    p = _gguf(conn, tmp_path, "Nine", "code")
    meta, weights = context.read_meta(p), context._weights(p)
    got = context.choose(meta, weights, 200 * GIB, 4, "f16", kv_cap=200 * GIB, need=1000)
    assert got.by_cases
    said = got._replace(why="memory: reworded")
    assert context._bound(meta, weights, 200 * GIB, 200 * GIB, None, 4, "f16", 200 * GIB, said, need=1000) == "cases"
    unsaid = got._replace(why="cases: looks like it", by_cases=False)
    assert context._bound(meta, weights, 200 * GIB, 200 * GIB, None, 4, "f16", 200 * GIB, unsaid, need=1000) != "cases"


def test_a_released_pinned_stem_leaves_its_room_to_the_router_plan(conn, tmp_path, monkeypatch):
    from harness import interactive, serving_hold
    from tests.test_context import ORNITH
    plan = {"url": "http://127.0.0.1:18083", "bytes": 10 * GIB, "lanes": {"decide": {"stem": "Decide-4B", "bytes": 10 * GIB}}}
    monkeypatch.setattr(interactive, "read", lambda: plan)
    monkeypatch.setattr(serving_hold, "released_at", lambda: {"Decide-4B": 1.0})
    monkeypatch.setattr(context, "_weights", lambda p: int(20.2 * GIB))
    _gguf(conn, tmp_path, context.ORNITH_STEM, "code", ORNITH)
    assert context.plan(conn, budget=int(30 * GIB), slots=4, kv_cap=100 * GIB)[0]["ctx"]
