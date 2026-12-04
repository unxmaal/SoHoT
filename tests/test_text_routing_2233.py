"""#2233: a text candidate filed under a closed lane still reaches the open lanes it is testable in, and extract and decide GGUF candidates are measured in claims."""
import pytest

from harness import lane_gate, lanes, screen
from harness import memory_store as ms
from harness.commands import measure as measure_cmd
from harness.commands import screen as screen_cmd
from tests.test_lane_gate_2164 import _Open, _powers, _queue  # noqa: F401
from tests.test_lane_gate_2164 import conn  # noqa: F401


def _gguf(c, name):
    c.execute("UPDATE proposals SET library = 'gguf' WHERE name = ?", (name,))
    c.commit()


def test_the_schema_lanes_are_testable_in_claims_and_a_text_filing_is_also_planned_in_the_rest():
    assert "claims" in lanes.testable_in("extract") and lanes.testable_in("decide") == ("decide", "claims")
    assert lanes.testable_in("claims") == ("claims",) and "claims" not in lanes.testable_in("code")
    assert lanes.also_in("code") == ("extract", "agent", "web", "svg")
    assert lanes.also_in("decide") == ("claims",) and lanes.also_in("claims") == ()
    assert lanes.also_in("svg") == () and lanes.also_in("web") == ()


def test_a_code_survivor_with_code_and_extract_closed_is_measured_in_web_svg_and_agent(conn, monkeypatch):
    _powers(monkeypatch, code=0.07, extract=0.07)
    _queue(conn, "org/text-model", "code", outcome="screened")
    got = measure_cmd.measurable(conn, 100)
    assert sorted(measure_cmd.lane_for(r) for r in got) == ["agent", "svg", "web"]


def test_an_extract_survivor_that_is_gguf_is_measured_in_claims_and_one_that_is_not_is_not(conn, monkeypatch):
    _powers(monkeypatch)
    _queue(conn, "org/ext-GGUF", "extract", outcome="screened")
    _queue(conn, "org/ext-mlx", "extract", outcome="screened")
    _queue(conn, "org/dec-GGUF", "decide", outcome="screened")
    for n in ("org/ext-GGUF", "org/dec-GGUF"):
        _gguf(conn, n)
    got = {(r["name"], measure_cmd.lane_for(r)) for r in measure_cmd.measurable(conn, 100)}
    assert ("org/ext-GGUF", "claims") in got and ("org/dec-GGUF", "claims") in got
    assert ("org/ext-mlx", "claims") not in got


def test_a_screen_plans_a_closed_lanes_text_candidate_in_the_first_open_lane(conn, monkeypatch):
    monkeypatch.setattr(ms, "connect", lambda *a, **k: _Open(conn))
    monkeypatch.setattr("harness.fetching.missing", lambda target: [])
    _powers(monkeypatch, code=0.07, extract=0.07)
    _queue(conn, "org/text-model", "code")
    plan = [{"name": "org/text-model", "lane": "code", "modality": "code", "state": "ready", "candidate": "org/text-model"}]
    got = screen_cmd._open_lanes(plan, record=True)
    assert [(r["name"], r["modality"]) for r in got] == [("org/text-model", "web")]
    assert got[0]["state"] == screen.READY


def test_a_text_candidate_with_every_text_lane_closed_is_held_back_and_recorded(conn, monkeypatch):
    monkeypatch.setattr(ms, "connect", lambda *a, **k: _Open(conn))
    monkeypatch.setattr("harness.fetching.missing", lambda target: [])
    _powers(monkeypatch, **{w: 0.07 for w in lanes.testable_in("code")})
    _queue(conn, "org/text-model", "code")
    plan = [{"name": "org/text-model", "lane": "code", "modality": "code", "state": "ready", "candidate": "org/text-model"}]
    assert screen_cmd._open_lanes(plan, record=True) == []
    assert lane_gate.open_in("code", {"code", "web", "svg", "extract", "agent", "claims"}) == ""


def test_a_gguf_claims_candidate_is_served_from_its_llama_server_stem(monkeypatch):
    monkeypatch.setattr("harness.gguf.fetched", lambda repo, conn=None: "m-Q4_K_M")
    assert screen.candidate_for("claims", "org/m-GGUF", "") == "llamacpp:m-Q4_K_M"
