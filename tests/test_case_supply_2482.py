"""#2482: a lane under its supply target gets holdout cases from its own synthesizer ahead of measurement; a lane at power gets none."""
import json
from types import SimpleNamespace

import pytest
import yaml

from evals import core
from harness import case_supply, cuts, holdout, lane_gate, power
from harness.commands import loop as loop_cmd

NOW = 2_000_000_000.0


def _need(monkeypatch, more, *, power_=0.7, unmeasured=False, draws=None):
    monkeypatch.setattr(case_supply, "need", lambda conn, lane, split=None: {
        "power": power_, "target": case_supply.target(), "holdout": 300, "more_holdout": more,
        "unmeasured": unmeasured, "draws": draws or {}})
    monkeypatch.setattr(case_supply, "refuse_source", lambda conn, lane, synth: "")


def _fails(lane, family, n):
    """Incumbent draws that fail on n cases of one family of the lane's shipped generator."""
    synth = case_supply.synth_for(lane)
    shipped = [c for c in holdout.lane_cases(lane) if c.source.parent.name == synth]
    ids = [c.id for c in shipped if case_supply.family_of_text(c.source.read_text(encoding="utf-8")) == family][:n]
    assert len(ids) == n, (family, len(ids))
    return {i: [False] for i in ids}


def _passes(lane, family, n):
    return {i: [True] for i in _fails(lane, family, n)}


def _only_fails(lane, family, n=12):
    """Draws where the incumbent fails `family` and passes every other family of the generator, each over the draws a rate needs."""
    synth = case_supply.synth_for(lane)
    got = {}
    by: dict = {}
    for cid, fam in case_supply.families_of(holdout.lane_cases(lane), synth).items():
        by.setdefault(fam, []).append(cid)
    for fam, ids in by.items():
        got.update({i: [fam != family] for i in ids[:max(n, case_supply.MIN_DRAWS)]})
    return got


# --- the shares ---

def test_families_the_incumbent_fails_take_the_supply_and_saturated_ones_take_none():
    rates = {"materials": [30, 34], "recipe": [20, 25], "invoice": [0, 40], "log": [1, 50]}
    got = case_supply.weights(rates, ["materials", "recipe", "invoice", "log"])
    assert set(got) == {"materials", "recipe"} and got["materials"] > got["recipe"]


def test_a_family_with_too_few_draws_takes_the_lane_mean_and_a_lane_it_never_fails_takes_nothing():
    rates = {"a": [40, 50], "b": [0, 50]}
    assert case_supply.weights(rates, ["a", "b", "new"])["new"] == pytest.approx(40 / 100)
    assert case_supply.weights({"a": [0, 60]}, ["a"]) == {}


def test_a_lane_with_no_draws_takes_every_family_alike():
    assert case_supply.weights({}, ["a", "b"]) == {"a": 1.0, "b": 1.0}


def test_pick_follows_the_shares_and_a_family_out_of_rows_hands_its_count_on():
    rows = [{"item": i, "family": "a"} for i in range(30)] + [{"item": 100 + i, "family": "b"} for i in range(3)]
    got = case_supply.pick(rows, 12, {"a": 1.0, "b": 1.0})
    assert len(got) == 12 and sum(1 for r in got if r["family"] == "b") == 3
    assert case_supply.pick(rows, 5, {"b": 1.0}) == rows[30:]


def _rows(**counts):
    return [{"item": f"{f}{i}", "family": f} for f, c in counts.items() for i in range(c)]


def _families(got):
    return sorted(r["family"] for r in got)


def test_pick_serves_the_heaviest_family_first_when_the_count_runs_out():
    got = case_supply.pick(_rows(a=5, b=5, c=5), 3, {"a": 1.0, "b": 1.0, "c": 2.0})
    assert _families(got) == ["a", "c", "c"]


def test_pick_serves_equal_shares_in_family_name_order_whatever_the_row_order():
    got = case_supply.pick(_rows(b=5, a=5), 1, {"b": 1.0, "a": 1.0})
    assert _families(got) == ["a"]


def test_pick_gives_every_family_with_a_share_a_row_before_a_second_to_any():
    assert _families(case_supply.pick(_rows(a=5, b=5, c=5), 3, {"a": 1.0, "b": 1.0, "c": 1.0})) == ["a", "b", "c"]


def test_pick_counts_follow_the_shares_over_several_passes():
    assert _families(case_supply.pick(_rows(a=20, b=20), 4, {"a": 1.0, "b": 3.0})) == ["a", "b", "b", "b"]
    assert _families(case_supply.pick(_rows(a=20, b=20), 8, {"a": 1.0, "b": 3.0})) == ["a"] * 2 + ["b"] * 6


def test_a_family_out_of_rows_hands_its_count_to_the_others_in_proportion_to_what_is_left():
    got = case_supply.pick(_rows(a=20, b=2, c=20), 12, {"a": 1.0, "b": 1.0, "c": 1.0})
    assert [sum(1 for r in got if r["family"] == f) for f in "abc"] == [5, 2, 5]


def test_pick_is_bounded_by_the_count_asked_for():
    assert case_supply.pick(_rows(a=5), 0, {"a": 1.0}) == []
    assert len(case_supply.pick(_rows(a=50, b=50), 7, {"a": 1.0, "b": 1.0})) == 7


def test_a_family_with_exactly_the_draws_a_rate_needs_takes_its_own_rate():
    n = case_supply.MIN_DRAWS
    rates = {"a": [n // 2, n], "b": [0, 100]}
    assert case_supply.weights(rates, ["a", "b"])["a"] == pytest.approx(0.5)
    assert case_supply.weights({"a": [n - 1, n - 1], "b": [0, 20]}, ["a", "b"])["a"] == pytest.approx((n - 1) / (n - 1 + 20))


def test_a_family_failing_at_exactly_the_floor_is_kept():
    floor = case_supply.FAIL_FLOOR
    n = 100
    rates = {"a": [round(floor * n), n], "b": [round(floor * n) * 5, n]}
    assert set(case_supply.weights(rates, ["a", "b"])) == {"a", "b"}


def test_families_under_the_floor_are_recorded_as_a_cut_and_none_dropped_records_none(monkeypatch):
    seen = []
    monkeypatch.setattr(cuts, "cut", lambda knob, what, **kw: seen.append((knob, what, kw)))
    rates = {"a": [40, 50], "b": [0, 50], "c": [0, 50]}
    case_supply.weights(rates, ["a", "b", "c"])
    assert seen == [("case_supply_fail_floor", "2 of 3 generator families under the floor", {"kept": 1, "dropped": 2})]
    seen.clear()
    case_supply.weights({"a": [40, 50], "b": [30, 50]}, ["a", "b"])
    assert seen == []


# --- a planted lane under power gets a run that raises its plan to the bar ---

@pytest.fixture
def local(tmp_path, monkeypatch):
    root = tmp_path / "cases"
    monkeypatch.setattr(core, "local_root", lambda: root)
    return root


def _holdout_added(lane, ids):
    side = holdout.for_lane(lane)
    return sum(1 for i in ids if side.side(i) == "holdout")


@pytest.mark.parametrize("lane", ["extract", "code"])
def test_a_lane_short_of_holdout_gets_cases_from_its_synthesizer(lane, local, monkeypatch):
    fam = {"extract": "materials", "code": "strs"}[lane]
    _need(monkeypatch, 12, draws=_only_fails(lane, fam))
    got = case_supply.top_up(None, lane, now=NOW, root=local)
    want = case_supply.cases_for(12)
    assert got["ran"] and got["added"] == want >= 12, got
    assert list(got["families"]) == [fam]
    cases = holdout.lane_cases(lane)
    supplied = [c for c in cases if f"{lane}-supply-" in c.id]
    assert len(supplied) == want and {c.id.split("-")[2] for c in supplied} == {fam}
    assert _holdout_added(lane, [c.id for c in supplied]) >= 12 * 0.5
    assert not any(c.private for c in supplied)
    assert case_supply.state()[lane]["added"] == want


def test_the_cases_added_to_a_planned_lane_take_its_plan_to_the_bar(local, monkeypatch):
    rates = [0.5] * 100 + [1.0] * 200
    target = case_supply.target()
    short = power.cases_needed(rates, 0.1, rho=0.5, target=target)
    assert short and short > 300
    monkeypatch.setattr(case_supply, "need", lambda conn, lane, split=None: {
        "power": 0.7, "target": target, "holdout": 300, "more_holdout": short - 300, "unmeasured": False, "draws": {}})
    monkeypatch.setattr(case_supply, "refuse_source", lambda *a: "")
    got = case_supply.top_up(None, "extract", now=NOW, root=local)
    side = holdout.for_lane("extract")
    ids = [c.id for c in holdout.lane_cases("extract") if "extract-supply-" in c.id]
    more = sum(1 for i in ids if side.side(i) == "holdout")
    assert got["added"] == len(ids) and more >= (short - 300) * 0.75
    after = rates + [rates[i % len(rates)] for i in range(more)]
    assert power.cases_needed(after, 0.1, rho=0.5, target=power.TARGET) <= len(after)


def test_a_second_run_inside_the_gap_writes_nothing_more(local, monkeypatch):
    _need(monkeypatch, 5)
    first = case_supply.top_up(None, "extract", now=NOW, root=local)
    again = case_supply.top_up(None, "extract", now=NOW + 60, root=local)
    assert first["ran"] and not again["ran"] and "supplied 60 s ago" in again["action"]
    later = case_supply.top_up(None, "extract", now=NOW + case_supply.MIN_GAP_S + 1, root=local)
    assert later["ran"] and later["added"] > 0
    batches = sorted(p.name for p in (local / "extract").iterdir())
    assert batches == [f"supply-extract_synth-{case_supply.SEED0}", f"supply-extract_synth-{case_supply.SEED0 + 1}"]


# --- negative controls ---

def test_a_lane_at_power_with_margin_gets_no_run(local, monkeypatch):
    _need(monkeypatch, 0, power_=0.9)
    got = case_supply.top_up(None, "extract", now=NOW, root=local)
    assert not got["ran"] and got["added"] == 0 and got["action"] == "at power with margin"
    assert not local.exists()
    assert case_supply.state()["extract"]["action"] == "at power with margin"


def test_an_unmeasured_lane_is_not_supplied_because_the_gate_never_judges_it(local, monkeypatch):
    _need(monkeypatch, 50, unmeasured=True)
    assert not case_supply.top_up(None, "extract", now=NOW, root=local)["ran"] and not local.exists()


def test_a_lane_no_holdout_size_reaches_is_not_supplied(local, monkeypatch):
    _need(monkeypatch, None)
    assert "no holdout size" in case_supply.top_up(None, "extract", now=NOW, root=local)["action"] and not local.exists()


def test_a_synthesizer_the_screens_reject_is_not_drawn_from(local, monkeypatch):
    _need(monkeypatch, 50)
    monkeypatch.setattr(case_supply, "refuse_source", lambda *a: "saturation: no headroom")
    got = case_supply.top_up(None, "extract", now=NOW, root=local)
    assert not got["ran"] and "rejected by its screens: saturation" in got["action"] and not local.exists()


def test_a_lane_whose_families_the_incumbent_never_fails_gets_no_run(local, monkeypatch):
    _need(monkeypatch, 50, draws=_passes("extract", "invoice", 60))
    got = case_supply.top_up(None, "extract", now=NOW, root=local)
    assert not got["ran"] and "fails no family" in got["action"] and not local.exists()


def test_a_lane_with_no_synthesizer_says_so():
    assert case_supply.top_up(None, "music", now=NOW)["action"] == "no synthesizer"


def test_the_real_screens_leave_a_generator_open_unless_its_incumbent_leaves_no_headroom(monkeypatch):
    from harness import holdout_sources as hs
    monkeypatch.setattr(hs, "stored_sampler", lambda conn: lambda src: hs.Evidence())
    assert case_supply.refuse_source(None, "extract", "extract_synth") == ""
    src = next(s for s in hs.generators("extract") if s.id == "gen:extract_synth")
    saturated = hs.Evidence(incumbent={r.id: [True] for r in src.rows})
    monkeypatch.setattr(hs, "stored_sampler", lambda conn: lambda s: saturated)
    assert "no headroom" in case_supply.refuse_source(None, "extract", "extract_synth")


# --- case rules ---

def test_a_case_whose_question_an_earlier_case_asks_is_dropped_by_content_not_id(local):
    from evals import importers
    from evals.importers import extract_synth
    rows = extract_synth.fetch(seed=case_supply.SEED0, count=extract_synth.COUNT)[:20]
    known: set = set()
    first = case_supply._written("extract", "extract_synth", extract_synth, rows, 1, local, known)
    again = case_supply._written("extract", "extract_synth", extract_synth, rows, 2, local, known)
    assert len(first) == 20 and again == []
    assert not (local / "extract" / "supply-extract_synth-2").exists()
    assert importers.CASES.name == "cases"


def test_supplied_code_cases_carry_their_reference_and_wrong_files_and_pass_the_known_answers(local):
    from evals import importers
    from evals.importers import code_synth
    rows = [r for r in code_synth.fetch(seed=case_supply.SEED0, count=60) if r["stratum"].startswith("strs")][:6]
    kept = case_supply._written("code", "code_synth", code_synth, rows, 3, local, set())
    folder = local / "code" / "supply-code_synth-3"
    cases = core.load_cases(folder)
    assert [c.id for c in cases] == sorted(kept) and len(kept) == 6
    got = importers.negative_control(cases, code_synth.RESPONDERS, code_synth.passes)
    assert got["reference"] == (6, 6) and got["wrong"][0] == 0


def test_a_supplied_case_gets_the_family_of_its_generator_and_stays_off_the_shipped_ids(local, monkeypatch):
    _need(monkeypatch, 6, draws=_only_fails("extract", "materials"))
    case_supply.top_up(None, "extract", now=NOW, root=local)
    shipped = {c.id for c in holdout.lane_cases("extract") if "supply" not in c.id}
    supplied = [c for c in holdout.lane_cases("extract") if "supply" in c.id]
    assert supplied and not shipped & {c.id for c in supplied}
    assert {holdout.family(c.id) for c in supplied} == {"extract-supply-materials"}
    att = yaml.safe_load(supplied[0].source.read_text(encoding="utf-8"))["attribution"]
    assert att["license"] == "generated" and att["supply"]["for"].endswith("#2482")


def test_a_generated_case_is_not_private_whichever_root_it_sits_in_and_a_written_one_still_is(tmp_path):
    gen = tmp_path / "gen.yaml"
    gen.write_text(yaml.safe_dump({"id": "g", "modality": "extract", "prompt": "q", "context": "c", "assert": {"equals": ["c"]},
                                   "attribution": {"license": "generated"}}), encoding="utf-8")
    own = tmp_path / "own.yaml"
    own.write_text(yaml.safe_dump({"id": "o", "modality": "extract", "prompt": "q", "context": "c", "assert": {"equals": ["c"]}}), encoding="utf-8")
    assert core.load_case(gen, private=True).private is False
    assert core.load_case(own, private=True).private is True


def test_a_lane_a_run_leaves_short_of_its_count_records_the_cut(local, monkeypatch):
    seen = []
    monkeypatch.setattr(cuts, "cut", lambda knob, what, **kw: seen.append((knob, kw.get("dropped"))))
    _need(monkeypatch, 9000, draws=_only_fails("extract", "materials"))
    got = case_supply.top_up(None, "extract", now=NOW, root=local)
    assert got["added"] <= case_supply.PER_RUN_MAX
    assert ("case_supply_per_run_max", case_supply.cases_for(9000) - case_supply.PER_RUN_MAX) in seen


# --- the close hook and the sweep ---

def test_a_lane_the_gate_closes_runs_the_hook_when_one_is_installed_and_a_downed_incumbent_does_not(monkeypatch):
    closed = {"extract": SimpleNamespace(kind="power", lane="extract", power=0.5, effect=0.1, why="w"),
              "web": SimpleNamespace(kind=lane_gate.DOWN, lane="web", power=0, effect=0, why="w")}
    monkeypatch.setattr(lane_gate, "shut", lambda conn, wanted, now=None: closed)
    monkeypatch.setattr(cuts, "cut", lambda *a, **k: None)
    rows = [{"name": "m", "lane": "extract"}, {"name": "n", "lane": "web"}]
    heard = []
    lane_gate.keep(None, rows)
    assert heard == []
    with lane_gate.when_closed(lambda conn, lanes: heard.append(lanes)):
        lane_gate.keep(None, rows)
    assert heard == [["extract"]]
    lane_gate.keep(None, rows)
    assert heard == [["extract"]]


def test_a_hook_that_raises_never_changes_what_the_gate_holds_back(monkeypatch):
    closed = {"extract": SimpleNamespace(kind="power", lane="extract", power=0.5, effect=0.1, why="w")}
    monkeypatch.setattr(lane_gate, "shut", lambda conn, wanted, now=None: closed)
    monkeypatch.setattr(cuts, "cut", lambda *a, **k: None)

    def boom(conn, lanes):
        raise RuntimeError("no disk")
    with lane_gate.when_closed(boom):
        kept, shut = lane_gate.keep(None, [{"name": "m", "lane": "extract"}])
    assert kept == [] and list(shut) == ["extract"]


def test_on_close_supplies_only_lanes_with_a_synthesizer(monkeypatch):
    asked = []
    monkeypatch.setattr(case_supply, "top_up", lambda conn, lane, **kw: asked.append((lane, kw["why"])) or {"lane": lane})
    case_supply.on_close(None, ["extract", "music", "code"])
    assert asked == [("extract", "lane closed"), ("code", "lane closed")]


def test_a_lane_that_fails_to_supply_does_not_stop_the_rest(monkeypatch):
    def top(conn, lane, **kw):
        if lane == "code":
            raise OSError("disk full")
        return {"lane": lane, "action": "ok", "added": 0, "ran": False}
    monkeypatch.setattr(case_supply, "top_up", top)
    got = case_supply.run(None, ["code", "extract"])
    assert got[0]["action"].startswith("failed: OSError") and got[1]["action"] == "ok"


def test_the_sweep_runs_the_supply_in_its_reverify_upkeep(monkeypatch):
    calls = []
    monkeypatch.setattr(loop_cmd, "_reverify", lambda: calls.append("reverify"))
    monkeypatch.setattr(loop_cmd, "_case_supply", lambda: calls.append("supply"))
    monkeypatch.setattr(loop_cmd, "_beat", lambda *a, **k: None)
    loop_cmd._upkeep("reverify")
    assert calls == ["reverify", "supply"]


# --- what the owner reads ---

def _ran(lane="extract"):
    case_supply._remember(lane, {"checked_at": NOW, "ran_at": NOW - 3600, "added": 1324, "power": 0.65, "target": 0.85,
                                 "holdout": 877, "more_holdout": 397, "action": "added 1324 case(s) in 5 batch(es)"})


def test_the_summary_names_each_lane_with_a_synthesizer_its_power_need_and_last_run():
    _ran()
    got = case_supply.summary(NOW)
    assert set(got) >= {"code", "extract"} and "music" not in got
    assert got["extract"]["added"] == 1324 and got["code"].get("ran_at") is None
    assert "power 0.65 of 0.85, needs 397 more holdout" in case_supply.status_line(got["extract"])
    assert "never ran" in case_supply.status_line(got["code"])


def test_the_lane_gate_status_and_the_status_page_carry_the_supply(monkeypatch):
    from harness import status_view
    _ran()
    monkeypatch.setattr(lane_gate, "gates", lambda conn, only="": {})
    got = lane_gate.status(None, NOW)
    assert got["supply"]["extract"]["added"] == 1324
    html = status_view._case_supply({**got, "as_of": NOW}, NOW)
    assert "data-panel='case-supply'" in html and "added 1324 case(s)" in html and "data-lane='extract'" in html
    assert "not read" in status_view._case_supply({"error": "x"}, NOW)


def test_soh_case_supply_status_prints_each_lane(capsys):
    from harness import cli
    _ran()
    assert cli.main(["case-supply", "status", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["lanes"]["extract"]["added"] == 1324


# --- the record the owner reads ---

def test_two_writers_of_the_record_never_drop_each_others_lane(monkeypatch):
    import threading
    import time as _t
    real = case_supply.state

    def state_(*a):
        got = real(*a)
        if threading.current_thread().name == "slow-writer":
            _t.sleep(0.3)
        return got
    monkeypatch.setattr(case_supply, "state", state_)

    t = threading.Thread(target=case_supply._remember, args=("code", {"added": 1}), name="slow-writer")
    t.start()
    _t.sleep(0.1)
    case_supply._remember("extract", {"added": 2})
    t.join()
    got = real()
    assert got["code"]["added"] == 1 and got["extract"]["added"] == 2


def test_a_check_after_a_run_keeps_the_runs_facts_and_updates_the_power_read():
    case_supply._remember("extract", {"ran_at": NOW, "added": 50, "power": 0.6, "action": "added 50 case(s) in 1 batch(es)"})
    case_supply._remember("extract", {"checked_at": NOW + 99, "power": 0.9, "action": "at power with margin"})
    got = case_supply.state()["extract"]
    assert got["added"] == 50 and got["ran_at"] == NOW and got["power"] == 0.9 and got["action"] == "at power with margin"


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/case_supply.py:state:except")
def test_no_record_yet_and_an_unreadable_record_are_told_apart(monkeypatch):
    from harness import paths
    assert case_supply.state() == {}
    (paths.home() / case_supply.STATE_FILE).write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not JSON"):
        case_supply.state()
    with pytest.raises(ValueError):
        case_supply.summary()
    (paths.home() / case_supply.STATE_FILE).write_text("[1]", encoding="utf-8")
    with pytest.raises(ValueError, match="table of lanes"):
        case_supply.state()
    (paths.home() / case_supply.STATE_FILE).unlink()
    (paths.home() / case_supply.STATE_FILE).mkdir()
    with pytest.raises(ValueError, match="cannot be read"):
        case_supply.state()


def test_an_unreadable_record_is_said_on_the_status_and_repaired_by_the_next_run(local, monkeypatch):
    from harness import paths, status_view
    (paths.home() / case_supply.STATE_FILE).write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(lane_gate, "gates", lambda conn, only="": {})
    got = lane_gate.status(None, NOW)
    assert got["supply"] == {} and "not JSON" in got["supply_error"]
    assert "not read: " in status_view._case_supply({**got, "as_of": NOW}, NOW)
    _need(monkeypatch, 0, power_=0.9)
    assert case_supply.top_up(None, "extract", now=NOW, root=local)["action"] == "at power with margin"
    assert case_supply.state()["extract"]["action"] == "at power with margin"
