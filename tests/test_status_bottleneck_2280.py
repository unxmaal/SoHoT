"""#2280: the lane bottleneck panel reads a lane's case files and the memory standing figure once per pass, not once per candidate."""
import pytest

from evals import core
from harness import feeds, lane_bottleneck, lane_gate, memory, prefilter, screen, wip
from harness import memory_store as ms

GIB = 1 << 30


@pytest.fixture
def conn(monkeypatch):
    c = ms.connect()
    monkeypatch.setattr(feeds, "dead", lambda store=None: [])
    yield c
    c.close()


def _put(c, name, lane="code"):
    ms.record(c, ms.Seen(name=name, source="test", url="", why="", relevance=0, kind="candidate",
                         registry=ms.HUGGINGFACE, lane=lane, resolved=name))
    ms.decide(c, name, "queued", tier=ms.INSPECT, detail="fits")
    c.execute("UPDATE proposals SET size_bytes = ? WHERE name = ?", (GIB, name))


def _rows(c, n):
    for i in range(n):
        _put(c, f"org/model-{i}")
    return [dict(r) for r in c.execute("SELECT * FROM proposals WHERE state = 'queued' ORDER BY id")]


def _count(monkeypatch, owner, name):
    calls = []
    real = getattr(owner, name)

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(owner, name, counted)
    return calls


def test_case_file_listings_do_not_grow_with_the_candidates_in_a_lane(conn, monkeypatch):
    prefilter.split(conn, _rows(conn, 1))
    listed = _count(monkeypatch, core, "files")
    prefilter.split(conn, _rows(conn, 2))
    few = len(listed)
    listed.clear()
    prefilter.split(conn, _rows(conn, 20))
    assert few >= 1 and len(listed) == few


def test_the_standing_figure_is_taken_once_per_split(conn, monkeypatch):
    stood = _count(monkeypatch, memory, "standing_gb")
    prefilter.split(conn, _rows(conn, 12))
    assert len(stood) == 1


def test_a_case_added_between_two_splits_is_seen_by_the_second(conn, monkeypatch):
    rows = _rows(conn, 3)
    prefilter.split(conn, rows)
    listed = _count(monkeypatch, core, "files")
    prefilter.split(conn, rows)
    first = len(listed)
    prefilter.split(conn, rows)
    assert len(listed) == 2 * first


def test_the_panel_hands_its_gate_to_wip_rather_than_rebuilding_it(conn, monkeypatch):
    _rows(conn, 2)
    asked = []
    monkeypatch.setattr(lane_gate, "shut", lambda *a, **k: asked.append(1) or {})
    monkeypatch.setattr(wip, "LIMIT", 2)
    lane_bottleneck.report(conn, gate={"closed": [], "down": [], "opened": []})
    assert asked == []


def _settled(sp):
    import threading
    for _ in range(100):
        if not sp._rebuilding.is_set():
            return
        threading.Event().wait(0.05)


def test_a_stale_page_is_served_at_once_and_rebuilt_behind_the_viewer(monkeypatch):
    import threading

    from harness import status_page as sp
    sp.forget()
    gate, built = threading.Event(), threading.Event()

    def slow(now):
        gate.wait(5)
        built.set()
        return {"generated": now, "n": 2}
    monkeypatch.setattr(sp, "_memoed", slow)
    sp.cached(1000.0, lambda now: {"generated": now, "n": 1})
    got = sp.cached(1000.0 + sp.REFRESH_S + 1, serve_stale=True)
    assert got["n"] == 1 and not built.is_set()
    gate.set()
    assert built.wait(5)
    _settled(sp)
    assert sp._cache["r"]["n"] == 2
    sp.forget()


def test_forget_discards_a_rebuild_already_running(monkeypatch):
    import threading

    from harness import status_page as sp
    sp.forget()
    gate = threading.Event()
    monkeypatch.setattr(sp, "_memoed", lambda now: gate.wait(5) and {"generated": now, "n": 2})
    sp.cached(1000.0, lambda now: {"generated": now, "n": 1})
    sp.cached(1000.0 + sp.REFRESH_S + 1, serve_stale=True)
    sp.forget()
    gate.set()
    _settled(sp)
    assert "r" not in sp._cache
