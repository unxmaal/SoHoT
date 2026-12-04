"""#2229: a closed lane's incumbent is queued onto the holdout cases it has no draws on, and the lane says what it lacks."""
import json
from types import SimpleNamespace

import pytest

from evals import run as er
from harness import adopt, holdout, incumbent_fill, lane_gate, reverify
from harness import workqueue as wq
from tests.test_reverify import DAY, NOW, check, conn, on, powered, queued, record_run  # noqa: F401

HOLD = [f"h{i:02d}" for i in range(10)]
SPLIT = SimpleNamespace(version=holdout.VERSION, dev=["d"], holdout=HOLD, as_dict=lambda: {"version": holdout.VERSION})


def _calc(draws, power=0.5, cases_needed=14):
    def calc(conn, lane, split, receipts=None, effect=None):
        plan = SimpleNamespace(power=power, unmeasured=False, cases_needed=cases_needed, rho=0.5)
        return lane_gate.Calc("k", "spec-a", draws, None, (), [], {}, 5, 0.1, 0, adopt.alpha_for(), plan)
    return calc


def _gate(monkeypatch, draws, **kw):
    monkeypatch.setattr(lane_gate, "calc", _calc(draws, **kw))
    return lane_gate.gate_for(None, "code", SPLIT)


def _filled(n=4):
    return {c: [True] for c in HOLD[:10 - n]}


def test_a_closed_lane_names_the_holdout_cases_its_incumbent_has_no_draws_on(monkeypatch):
    g = _gate(monkeypatch, _filled(4))
    assert g.inc_spec == "spec-a" and list(g.unmeasured) == HOLD[6:]
    assert g.lacks == "incumbent draws on 4 of 10 holdout cases and 4 more holdout cases at the projected rates"
    assert g.as_dict()["lacks"] == g.lacks and g.as_dict()["unmeasured"] == 4


def test_a_lane_with_every_case_measured_lacks_only_holdout_cases(monkeypatch):
    g = _gate(monkeypatch, _filled(0))
    assert not g.unmeasured and g.lacks == "4 more holdout cases"


def test_a_lane_no_holdout_size_can_open_says_so(monkeypatch):
    assert _gate(monkeypatch, _filled(0), cases_needed=None).lacks == "no holdout size reaches it"


def test_status_says_none_for_an_open_lane_and_what_a_closed_one_lacks(monkeypatch):
    gate = _gate(monkeypatch, _filled(4))
    monkeypatch.setattr(lane_gate, "gates", lambda conn, only="": {"code": gate, "svg": None})
    monkeypatch.setattr(lane_gate, "override", lambda *a, **k: None)
    got = lane_gate.status(None)
    assert got["lacks"] == {"code": gate.lacks, "svg": "none (open)"} and got["closed"][0]["lacks"] == gate.lacks


@pytest.fixture
def closed(monkeypatch):
    gate = lane_gate.Gate("code", 0.5, 0.1, 10, 14, 4, 10, inc_spec="q3-4b", unmeasured=tuple(HOLD[6:]))
    monkeypatch.setattr(lane_gate, "gates", lambda conn, only="": {"code": gate})
    return gate


def _fills(conn):
    return [j for j in wq.jobs(conn=conn) if j["requested_by"] == incumbent_fill.REQUESTED_BY]


def test_reverify_queues_the_incumbent_on_just_the_unmeasured_holdout_cases_of_a_closed_lane(conn, closed):
    record_run(conn, "code", [("q3-4b", f"d{i}", True) for i in range(5)], at=NOW - DAY, receipt={"split": "dev"})
    got = check(conn, lane="")
    [job] = _fills(conn)
    argv = job["argv"]
    assert argv[argv.index("--candidates") + 1] == "q3-4b" and argv[argv.index("--split") + 1] == "holdout"
    assert json.load(open(argv[argv.index("--only") + 1], encoding="utf-8")) == HOLD[6:]
    assert [f["job"] for f in got["filled"]] == [job["id"]]


def test_a_dry_run_and_a_hold_queue_nothing(conn, closed):
    assert [f["cases"] for f in check(conn, lane="", dry_run=True)["filled"]] == [4] and _fills(conn) == []


def test_the_same_cases_are_not_queued_twice_nor_again_once_done(conn, closed):
    check(conn, lane="")
    assert [f["skip"] for f in check(conn, lane="")["filled"]][0].endswith("is pending for these cases")
    [job] = _fills(conn)
    conn.execute("UPDATE jobs SET state = 'done', finished_at = ? WHERE id = ?", (NOW - 9 * DAY, job["id"]))
    conn.commit()
    assert "is done for these cases" in check(conn, lane="")["filled"][0]["skip"] and len(_fills(conn)) == 1


def test_a_failed_fill_is_retried_after_a_day_not_before(conn, closed):
    check(conn, lane="")
    [job] = _fills(conn)
    conn.execute("UPDATE jobs SET state = 'failed', finished_at = ? WHERE id = ?", (NOW - 3600, job["id"]))
    conn.commit()
    assert "less than a day ago" in check(conn, lane="")["filled"][0]["skip"]
    conn.execute("UPDATE jobs SET finished_at = ? WHERE id = ?", (NOW - 2 * DAY, job["id"]))
    conn.commit()
    check(conn, lane="")
    assert len(_fills(conn)) == 2


def test_a_lane_scoped_check_fills_only_that_lane(conn, closed):
    assert check(conn, lane="web")["filled"] == [] and _fills(conn) == []


def test_only_keeps_the_cases_the_file_names(tmp_path):
    cases = [SimpleNamespace(id=f"{c}#r{r}") for c in HOLD for r in (0, 1)]
    path = tmp_path / "only.json"
    path.write_text(json.dumps(HOLD[6:]), encoding="utf-8")
    assert {c.id.split("#")[0] for c in er.only_ids(cases, str(path))} == set(HOLD[6:])
    assert er.only_ids(cases, None) is cases
