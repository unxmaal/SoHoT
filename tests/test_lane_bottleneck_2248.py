"""#2248: each lane's row names the one constraint binding it, read from the code that enforces it."""
import pytest

from harness import feeds, lane_bottleneck, lane_gate, refetch, wip
from harness import memory_store as ms
from harness import status_view as sv

GIB = 1 << 30


@pytest.fixture
def conn(monkeypatch):
    c = ms.connect()
    monkeypatch.setattr(lane_gate, "shut", lambda conn, wanted, now=None: {})
    monkeypatch.setattr(wip, "LIMIT", 2)
    monkeypatch.setattr(feeds, "dead", lambda store=None: [])
    yield c
    c.close()


def _put(c, name, lane, outcome="queued", library="", tier=ms.INSPECT, until="", reason=""):
    ms.record(c, ms.Seen(name=name, source="test", url="", why="", relevance=0, kind="candidate",
                         registry=ms.HUGGINGFACE, lane=lane, resolved=name))
    ms.decide(c, name, "queued", tier=ms.INSPECT, detail="fits")
    if tier != ms.INSPECT:
        ms.decide(c, name, "queued", tier=tier, detail="fits", until=until, reason=reason)
    c.execute("UPDATE proposals SET size_bytes = ?, library = ? WHERE name = ?", (4 * GIB, library, name))
    if outcome != "queued":
        ms.decide(c, name, outcome, tier=ms.SCREEN, detail="passed")


def _gate(*lanes_):
    return {"closed": [lane_gate.Gate(lane=x, power=0.5, effect=0.1, holdout=4, cases_needed=9, more_holdout=5,
                                      more_cases=6).as_dict() for x in lanes_], "down": [], "opened": []}


def _by_lane(conn, gate=None):
    return {r["lane"]: r for r in lane_bottleneck.report(conn, gate=gate or _gate())["lanes"]}


def test_each_constraint_binds_one_lane_and_its_row_names_it(conn, monkeypatch):
    _put(conn, "org/gated", "code")
    _put(conn, "org/gated2", "code", library="comfyui")
    _put(conn, "org/gap1", "image", library="comfyui")
    _put(conn, "org/gap2", "image", library="comfyui")
    _put(conn, "org/held1", "svg", "screened")
    _put(conn, "org/held2", "svg", "screened")
    _put(conn, "org/next", "svg")
    _put(conn, "org/huge", "decide", tier=ms.SCREEN, until="room_gb:>9999", reason="memory")
    _put(conn, "org/idle", "ocr")
    _put(conn, "org/budget", "extract")
    monkeypatch.setattr(refetch, "holds", lambda conn, repo, via, owner="", now=None: "landed 1 h ago" if repo == "org/budget" else "")
    monkeypatch.setattr(feeds, "dead", lambda store=None: [{"name": "reddit-x", "failures": 5, "last_error": "HTTP 404"}])
    monkeypatch.setattr(feeds, "load_sources", lambda *a, **k: [type("S", (), {"name": "reddit-x", "reaches": ("tts",), "lane": "tts"})()])
    rows = _by_lane(conn, _gate("code"))
    assert {k: rows[k]["constraint"] for k in ("code", "image", "svg", "decide", "ocr", "extract", "tts", "agent")} == {
        "code": lane_bottleneck.GATE, "image": lane_bottleneck.RUNNER, "svg": lane_bottleneck.SLOTS,
        "decide": lane_bottleneck.MEMORY, "ocr": lane_bottleneck.UNSCREENED, "extract": lane_bottleneck.FETCH,
        "tts": lane_bottleneck.DEAD, "agent": lane_bottleneck.NONE}


def test_a_closed_lane_says_what_it_lacks_and_routes_to_the_growth_issue(conn):
    _put(conn, "org/a", "code", library="comfyui")
    got = _by_lane(conn, _gate("code"))["code"]
    assert got["count"] == 1 and got["relief"] == lane_gate.Gate(lane="code", power=0.5, effect=0.1, holdout=4, cases_needed=9,
                                                                  more_holdout=5, more_cases=6).lacks
    assert got["route"]["url"] == lane_gate.GROWTH_ISSUE


def test_an_incumbent_down_lane_is_closed_with_its_reverify_as_relief(conn):
    _put(conn, "org/a", "code")
    gate = {"closed": [], "opened": [], "down": [{"lane": "code", "why": "its server is gone", "runner": "r", "pair": "p", "at": 1}]}
    got = _by_lane(conn, gate)["code"]
    assert got["constraint"] == lane_bottleneck.GATE and "reverify" in got["relief"]


def test_runner_gaps_group_by_runner_and_format_into_one_issue_draft_each(conn):
    _put(conn, "org/gap1", "image", library="comfyui")
    _put(conn, "org/gap2", "image", library="comfyui")
    _put(conn, "org/gap3", "image", library="other-lib")
    got = _by_lane(conn)["image"]
    assert got["count"] == 3 and sorted(got["by"].values()) == [1, 2]
    drafts = {d["title"]: d["body"] for d in got["route"]["drafts"]}
    assert len(drafts) == 2 and any("org/gap1" in b and "org/gap2" in b for b in drafts.values())


def test_a_lane_names_its_other_constraints_after_the_binding_one(conn):
    _put(conn, "org/gap1", "image", library="comfyui")
    _put(conn, "org/gap2", "image", library="comfyui")
    _put(conn, "org/huge", "image", tier=ms.SCREEN, until="room_gb:>9999", reason="memory")
    got = _by_lane(conn)["image"]
    assert got["constraint"] == lane_bottleneck.RUNNER and got["also"] == [{"constraint": lane_bottleneck.MEMORY, "count": 1}]


def test_a_memory_row_reads_can_load_for_what_it_needs(conn, monkeypatch):
    from harness import memory
    monkeypatch.setattr(memory, "can_load", lambda need, *a, **k: ("window", f"needs {need} GB, 24.2 free"))
    _put(conn, "org/big", "decide", tier=ms.SCREEN, until="room_gb:>48.9", reason="memory")
    got = _by_lane(conn)["decide"]
    assert got["constraint"] == lane_bottleneck.MEMORY and "48.9" in got["detail"]
    monkeypatch.setattr(memory, "can_load", lambda need, *a, **k: ("now", ""))
    assert _by_lane(conn)["decide"]["constraint"] == lane_bottleneck.UNSCREENED


def test_a_lane_with_no_candidate_says_what_it_has(conn):
    rows = _by_lane(conn)
    assert rows["agent"]["detail"] == "no proposal has ever carried the lane"
    ms.record(conn, ms.Seen(name="2601.0001", source="arxiv", url="", why="", relevance=0, kind="candidate", registry="", lane="web"))
    assert "unjudged" in _by_lane(conn)["web"]["detail"]


def test_the_page_row_shows_the_lane_its_constraint_and_the_draft(conn):
    _put(conn, "org/gap1", "image", library="comfyui")
    html = sv._bottleneck(lane_bottleneck.report(conn, gate=_gate()), 0.0)
    assert "data-lane='image'" in html and "data-constraint='runner gap'" in html and "issue draft" in html
    assert "not read" in sv._bottleneck({"error": "x"}, 0.0)


def test_a_candidate_larger_than_any_load_here_is_a_memory_constraint(conn):
    _put(conn, "org/vast", "decide")
    conn.execute("UPDATE proposals SET size_bytes = ? WHERE name = 'org/vast'", (9999 * GIB,))
    got = _by_lane(conn)["decide"]
    assert got["constraint"] == lane_bottleneck.MEMORY and "9999" in got["detail"]


def test_a_dead_source_reaching_a_lane_with_candidates_is_named_beside_its_constraint(conn, monkeypatch):
    _put(conn, "org/gap1", "image", library="comfyui")
    monkeypatch.setattr(feeds, "dead", lambda store=None: [{"name": "reddit-x", "failures": 5, "last_error": "HTTP 404"}])
    monkeypatch.setattr(feeds, "load_sources", lambda *a, **k: [type("S", (), {"name": "reddit-x", "reaches": ("image",), "lane": "image"})()])
    got = _by_lane(conn)["image"]
    assert got["constraint"] == lane_bottleneck.RUNNER and got["also"] == [{"constraint": lane_bottleneck.DEAD, "count": 1}]


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/lane_bottleneck.py:_queued:verdicts")
def test_a_row_queued_by_another_machines_verdict_still_counts_against_its_lane(conn):
    _put(conn, "org/gap1", "image", library="comfyui")
    other = conn.execute("INSERT INTO machines (fingerprint, first_seen, last_seen) VALUES ('other-box', 1, 1)").lastrowid
    conn.execute("UPDATE verdicts SET machine_id = ?", (other,))
    got = _by_lane(conn)["image"]
    assert got["constraint"] == lane_bottleneck.RUNNER and got["count"] == 1


def test_settled_unlaned_row_is_not_a_stoppage_2258(conn):
    from harness import unlaned
    _put(conn, "org/tool", "")
    _put(conn, "org/loose", "")
    conn.execute("UPDATE proposals SET lane_source = ? WHERE name = ?", (unlaned.NONE + unlaned.TOOL, "org/tool"))
    rep = lane_bottleneck.report(conn, gate=_gate())
    assert rep["unlaned"] == 1
    assert rep["settled"] == {unlaned.TOOL: 1}
