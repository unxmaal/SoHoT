"""#2228: a judged candidate still screens, a repository nothing fetches is no waiting row, a restated queued verdict is written once."""
import pytest

from harness import fetching, lane_gate, prefilter
from harness import memory_store as ms
from harness.commands import loop as loop_cmd

GATE = "{lane} lane closed to challengers: power {p} at +0.10 is under lane_gate_power 0.80, needs {n} more holdout cases"


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def _queued(c, name, lane="stt", kind="weights"):
    ms.record(c, ms.Seen(name=name, source="test", url="", why="", relevance=0, kind="candidate",
                         registry=ms.HUGGINGFACE, lane=lane, resolved=name))
    ms.decide(c, name, "queued", tier=ms.INSPECT, detail="fits: 0.7 GiB")


def test_a_judged_candidate_stays_in_the_screen_queue(conn):
    _queued(conn, "org/judged-asr")
    ms.decide(conn, "org/judged-asr", "queued", tier=ms.JUDGE, detail="scored low", score=0.2)
    _queued(conn, "org/plain-asr")
    assert [r["name"] for r in loop_cmd._queueable(conn, "stt")[0]] == ["org/plain-asr"]
    assert sorted(r["name"] for r in loop_cmd._queueable(conn, "stt", scored=True)[0]) == [
        "org/judged-asr", "org/plain-asr"]


def test_a_source_repository_with_no_weights_on_disk_is_a_runner_gap(conn, monkeypatch):
    monkeypatch.setattr(fetching, "have", lambda name, conn=None: False)
    row = {"name": "org/server", "resolved": "org/server", "lane": "stt", "kind": "repo", "registry": ms.GITHUB, "attaches_to": ""}
    gap = fetching.runnable_gap(conn, row)
    assert gap and gap[0] == "queued" and "source repository" in gap[1]
    assert fetching.runnable_gap(conn, {**row, "kind": "weights"}) is None
    assert fetching.runnable_gap(conn, {**row, "registry": ms.HUGGINGFACE}) is None
    monkeypatch.setattr(fetching, "have", lambda name, conn=None: True)
    assert fetching.runnable_gap(conn, row) is None


def test_a_gate_verdict_that_differs_only_in_its_numbers_is_written_once(conn):
    _queued(conn, "org/coder", lane="code")
    rows = [{"name": "org/coder", "lane": "code"}]

    class G:
        kind = "power"

        def __init__(self, p, n):
            self.why = GATE.format(lane="code", p=p, n=n)

    def count():
        return conn.execute("SELECT COUNT(*) FROM verdicts WHERE tier = 'fetch'").fetchone()[0]

    lane_gate.record(conn, rows, {"code": G("0.74", 29)})
    assert count() == 1
    lane_gate.record(conn, rows, {"code": G("0.75", 28)})
    lane_gate.record(conn, rows, {"code": G("0.74", 29)})
    assert count() == 1
    lane_gate.record(conn, rows, {"code": type("D", (), {"kind": "down", "why": "code lane closed to challengers: down"})()})
    assert count() == 2


def test_a_prefilter_refetch_that_differs_only_in_its_age_is_written_once(conn):
    _queued(conn, "org/big", lane="image")
    said = "org/big was downloaded {h} h ago (19.1 GiB) and no verdict was written since"

    def count():
        return conn.execute("SELECT COUNT(*) FROM verdicts WHERE tier = 'fetch'").fetchone()[0]

    for h in ("17.5", "17.8", "18.6"):
        prefilter.record(conn, {"org/big": (prefilter.REFETCH, said.format(h=h))})
    assert count() == 1
    prefilter.record(conn, {"org/big": (prefilter.RUNNER, "no runner")})
    assert count() == 2


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/memory_store/transitions.py:restated:verdicts")
def test_a_restated_check_reads_only_the_named_proposals_state_row(conn):
    detail = GATE.format(lane="code", p="0.74", n=29)
    _queued(conn, "org/a", lane="code")
    _queued(conn, "org/b", lane="code")
    ms.decide(conn, "org/a", "queued", tier=ms.FETCH, detail=detail)
    assert ms.restated(conn, "org/a", "queued", ms.FETCH, detail)
    assert not ms.restated(conn, "org/b", "queued", ms.FETCH, detail)
    assert not ms.restated(conn, "org/never-seen", "queued", ms.FETCH, detail)
    ms.record(conn, ms.Seen(name="org/c", source="test", url="", why="", relevance=0, kind="candidate",
                            registry=ms.HUGGINGFACE, lane="code", resolved="org/c"))
    assert not ms.restated(conn, "org/c", "queued", ms.FETCH, detail)


def test_a_state_row_with_no_detail_restates_a_verdict_with_no_detail(conn):
    _queued(conn, "org/bare", lane="code")
    ms.decide(conn, "org/bare", "queued", tier=ms.FETCH, detail="")
    assert ms.restated(conn, "org/bare", "queued", ms.FETCH, "")
    assert not ms.restated(conn, "org/bare", "queued", ms.FETCH, "closed to challengers")
    assert not ms.restated(conn, "org/bare", "queued", ms.FETCH, "XXXX")


def test_a_restated_check_needs_the_same_tier_outcome_and_wording(conn):
    said = "closed to challengers: power 0.74 needs 29 more cases"
    _queued(conn, "org/d", lane="code")
    ms.decide(conn, "org/d", "queued", tier=ms.FETCH, detail=said)
    assert ms.restated(conn, "org/d", "queued", ms.FETCH, "closed to challengers: power 0.75 needs 28 more cases")
    assert not ms.restated(conn, "org/d", "queued", ms.FETCH, "closed to challengers: down")
    assert not ms.restated(conn, "org/d", "queued", ms.INSPECT, said)
    assert not ms.restated(conn, "org/d", "held", ms.FETCH, said)
    assert not ms.restated(conn, "org/d", "queued", ms.FETCH, "")
    assert not ms.restated(conn, "org/d", "queued", ms.FETCH, "#")
