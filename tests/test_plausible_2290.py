"""Plausible challengers beside adoptions in the discovery yield: an empty month with none reads unlike one with several. #2290."""
from __future__ import annotations

from harness import pipeline_yield as py
from harness import status_view as sv
from tests.test_pipeline_yield_2163 import NOW, _gather, _lanes, _measure, _me, _proposal


def _look(conn, pid: int, ago_days: float, outcome: str = "declined", **v) -> None:
    conn.execute("INSERT INTO verdicts (proposal_id, tier, outcome, event, reason, failure_class, lane, decided_at, machine_id) VALUES (?,?,?,?,?,?,?,?,?)",
                 (pid, "adopt", outcome, v.get("event", ""), v.get("reason", "candidate"), v.get("failure_class", ""), "a",
                  NOW - ago_days * 86400, _me(conn)))


def _only_futile(conn) -> None:
    for _ in range(3):
        _measure(conn, "a", 1, "declined", event="futility")


def _worse_and_underpowered(conn) -> None:
    _measure(conn, "a", 1, "declined", event="worse")
    _measure(conn, "a", 1, "declined", event="worse")
    _measure(conn, "a", 2, "declined", reason="limit", failure_class="underpowered")
    _measure(conn, "a", 1, "declined", event="futility")


def test_a_lane_whose_first_looks_were_all_futile_has_no_plausible_challenger():
    a = _lanes(_gather(_only_futile))["a"]
    assert (a["adopted"], a["plausible"]) == (0, 0)
    assert py.adopted_of(a) == "0 adopted of 0 plausible"


def test_a_lane_with_unfutile_first_looks_and_no_adoption_reads_zero_of_n():
    a = _lanes(_gather(_worse_and_underpowered))["a"]
    assert (a["adopted"], a["plausible"]) == (0, 3)
    assert py.adopted_of(a) == "0 adopted of 3 plausible"


def test_only_a_candidates_first_look_counts_and_a_look_before_the_window_keeps_it_out():
    def plant(conn):
        again = _proposal(conn, "org/again", "a")
        _look(conn, again, 20, event="worse")
        _look(conn, again, 2, event="worse")
        quick = _proposal(conn, "org/quick", "a")
        _look(conn, quick, 3, event="futility")
        _look(conn, quick, 2, "measured")
    r = _gather(plant)
    a7, a30 = _lanes(r, "7")["a"], _lanes(r, "30")["a"]
    assert (a7["plausible"], a7["adopted"]) == (0, 1)
    assert (a30["plausible"], a30["adopted"]) == (1, 1)


def test_the_status_panel_and_soh_yield_show_the_count_with_its_window():
    r = _gather(_worse_and_underpowered)
    html = sv._yield({**r, "as_of": NOW}, NOW)
    assert "7 d adopted of plausible" in html and "30 d adopted of plausible" in html
    assert "data-plausible='3'" in html and "0 adopted of 3 plausible" in html
    text = "\n".join(py.render(r))
    assert "adoptions 0 adopted of 3 plausible in the last 7 d" in text


def test_soh_yield_prints_zero_of_zero_for_a_month_of_futile_first_looks():
    text = "\n".join(py.render(_gather(_only_futile)))
    assert "adoptions 0 adopted of 0 plausible in the last 30 d" in text
