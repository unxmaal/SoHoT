"""#2584: non-model rows are cost-gated too, an owner ask lifts a ceiling from the store, and the night's split is one cumulative line."""
import datetime
from types import SimpleNamespace

import pytest

from harness import model_cost, nonmodel_share, owner_ask
from harness import memory_store as ms
from harness.commands import loop as loop_cmd
from harness.commands import measure as measure_cmd
from tests.test_resume_813 import _sweep

INC = "llamacpp:Ornith-1.5-35B-Q4_K_M"
WINDOW = 180 * 60.0


def _method(head):
    return {"name": f"{head}:{INC}", "lane": "code"}


def _model(n):
    return {"name": f"org/Model-{n}B-GGUF", "lane": "code"}


def _cost(**kw):
    return model_cost.Cost(**{**dict(name="m", size_gb=10.0, fetch_min=0.0, gpu_min=20.0), **kw})


@pytest.fixture
def conn(tmp_path):
    c = ms.connect()
    yield c
    c.close()


def _proposal(conn, name, gb):
    conn.execute("INSERT INTO proposals (name, lane, size_bytes, first_seen, last_seen) VALUES (?, 'code', ?, 0, 0)", (name, int(gb * model_cost.GIB)))


def test_a_non_model_row_over_a_ceiling_is_refused_and_does_not_take_the_share(conn):
    big, small = _method("best-of:3"), _method("plan")
    weigh = lambda r: _cost(name=r["name"], over="1500 min of fetch and GPU", knobs=("measure_model_max_min",)) if r is big else _cost(name=r["name"])  # noqa: E731
    plan = nonmodel_share.reserve([big, small, _model(7)], WINDOW, lambda r: 30.0, weigh=weigh, conn=conn)
    assert [r["name"] for r in plan.queue][0] == small["name"] and big not in plan.queue
    assert [r["name"] for r, _ in plan.refused_nonmodel] == [big["name"]] and plan.refused == []
    assert any("method refused" in x for x in plan.lines())
    from harness import cuts
    got = {r["knob"]: r["dropped"] for r in conn.execute(f"SELECT knob, dropped FROM {cuts.TABLE}")}
    assert got["measure_model_max_min"] == 1


def test_a_refused_non_model_row_is_kept_when_lifted_or_paused():
    big = _method("best-of:3")
    lifted = lambda r: _cost(name=r["name"], over="x", lifted="owner request")  # noqa: E731
    assert big in nonmodel_share.reserve([big], WINDOW, lambda r: 30.0, weigh=lifted).queue
    refused = lambda r: _cost(name=r["name"], over="x")  # noqa: E731
    assert big not in nonmodel_share.reserve([big], WINDOW, lambda r: 30.0, weigh=refused).queue
    assert big in nonmodel_share.reserve([big], WINDOW, lambda r: 30.0, weigh=refused, exempt={big["name"]}).queue


def test_weigh_spec_prices_a_method_by_its_own_gpu_minutes_and_its_base_size(conn, monkeypatch):
    monkeypatch.delenv(model_cost.OWNER_ENV, raising=False)
    spec = _method("best-of:3")["name"]
    assert not model_cost.weigh_spec(conn, spec, 120.0, rate=1e9).refused
    long = model_cost.weigh_spec(conn, spec, model_cost.MAX_MIN + 60, rate=1e9)
    assert long.refused and long.name == spec and "ceiling" in long.over
    _proposal(conn, "Ornith-1.5-35B-Q4_K_M", model_cost.MAX_GB + 10)
    big = model_cost.weigh_spec(conn, spec, 120.0, rate=1e9)
    assert big.refused and "GB on disk" in big.over
    assert not model_cost.weigh_spec(conn, spec, 120.0, posterior=model_cost.STRONG_POSTERIOR, rate=1e9).refused


def test_the_measure_step_gates_a_non_model_row_on_a_large_base(conn, monkeypatch):
    from harness import measure_gain
    monkeypatch.delenv(model_cost.OWNER_ENV, raising=False)
    monkeypatch.setattr(measure_gain, "context", lambda s: None)
    _proposal(conn, "Ornith-1.5-35B-Q4_K_M", model_cost.MAX_GB + 10)
    monkeypatch.setattr(measure_gain, "score", lambda ctx, row, want: SimpleNamespace(minutes=30.0, posterior=None, bounded=False))
    got = loop_cmd._by_share(conn, [_method("best-of:3"), _model(7)], "code", None, say=lambda *a: None)
    assert [r["name"] for r in got] == [_model(7)["name"]]


def test_an_owner_ask_in_the_store_lifts_a_ceiling_without_the_env_var(conn, monkeypatch):
    monkeypatch.delenv(model_cost.OWNER_ENV, raising=False)
    _proposal(conn, "org/Big-70B", 80)
    assert model_cost.weigh(conn, "org/Big-70B", 30.0, rate=1e9).refused
    owner_ask.add(conn, "org/Big-70B")
    assert model_cost.weigh(conn, "org/Big-70B", 30.0, rate=1e9).lifted == "owner request"
    assert owner_ask.names(conn) == {"org/Big-70B"} and owner_ask.remove(conn, "org/Big-70B") and not owner_ask.remove(conn, "org/Big-70B")
    assert model_cost.weigh(conn, "org/Big-70B", 30.0, rate=1e9).refused


def test_an_owner_ask_for_a_method_spec_or_its_base_lifts_the_non_model_ceiling(conn, monkeypatch):
    monkeypatch.delenv(model_cost.OWNER_ENV, raising=False)
    spec = _method("best-of:3")["name"]
    assert model_cost.weigh_spec(conn, spec, model_cost.MAX_MIN + 1, rate=1e9).refused
    owner_ask.add(conn, spec)
    assert model_cost.weigh_spec(conn, spec, model_cost.MAX_MIN + 1, rate=1e9).lifted == "owner request"
    owner_ask.remove(conn, spec)
    owner_ask.add(conn, INC)
    assert not model_cost.weigh_spec(conn, spec, model_cost.MAX_MIN + 1, rate=1e9).refused


def test_a_model_requested_through_discover_counts_as_an_owner_ask(conn, monkeypatch):
    from harness import owner_request
    monkeypatch.delenv(model_cost.OWNER_ENV, raising=False)
    _proposal(conn, "org/Big-70B", 80)
    owner_request.request(conn, "org/Big-70B")
    assert model_cost.weigh(conn, "org/Big-70B", 30.0, rate=1e9).lifted == "owner request"


def test_the_owner_ask_verb_adds_lists_and_removes(capsys):
    from harness import cli
    assert cli.main(["owner-ask", "add", "org/Big-70B", "best-of:3:x"]) == 0
    assert cli.main(["owner-ask", "list"]) == 0
    out = capsys.readouterr().out
    assert "org/Big-70B" in out and "best-of:3:x" in out
    assert cli.main(["owner-ask", "remove", "org/Big-70B"]) == 0
    assert cli.main(["owner-ask", "add"]) == 1
    capsys.readouterr()
    cli.main(["owner-ask", "list"])
    out = capsys.readouterr().out
    assert "org/Big-70B" not in out and "best-of:3:x" in out


def _at(day, hour):
    return datetime.datetime(2026, 12, day, hour).timestamp()


def test_a_night_is_one_label_from_evening_to_morning():
    assert nonmodel_share.night_of(_at(21, 23)) == nonmodel_share.night_of(_at(22, 7)) == "2026-12-21"
    assert nonmodel_share.night_of(_at(22, 13)) == "2026-12-22"


def test_the_night_split_adds_up_across_cycles_and_a_new_night_starts_fresh(conn):
    one, two = nonmodel_share.Split(), nonmodel_share.Split()
    one.add(_method("plan"), 1200)
    two.add(_model(9), 600)
    nonmodel_share.record_night(conn, one, _at(21, 23))
    night, total = nonmodel_share.record_night(conn, two, _at(22, 3))
    assert night == "2026-12-21" and total.seconds == {"method": 1200.0, "model": 600.0}
    assert "non-model 67% against the 75% target" in total.line(scope=f"for the night of {night}")
    _, fresh = nonmodel_share.record_night(conn, two, _at(22, 23))
    assert fresh.seconds == {"model": 600.0}


def test_two_queue_jobs_log_one_cumulative_night_line(monkeypatch, capsys):
    now = [_at(21, 23)]
    took = {"plan": 1200.0, "org/Model-9B-GGUF": 600.0}

    def measure(a, row, sweep=None):
        now[0] += took[row["name"].split(":")[0]]
        return 0
    monkeypatch.setattr(measure_cmd, "_measure_and_adopt", measure)
    monkeypatch.setattr(loop_cmd, "_beat", lambda *a, **k: None)
    sweeps = []
    for row in (_method("plan"), _model(9)):
        sweep = _sweep()
        sweep.clock = lambda: now[0]
        loop_cmd._measure_all(None, [row], sweep, [], room=lambda r: (True, None, ""))
        sweeps.append(sweep)
    last = [x for x in sweeps[1].lines if x.startswith("measure split achieved for the night of 2026-12-21")]
    assert last and "method 20 min (67%)" in last[0] and "model 10 min (33%)" in last[0]
    assert "non-model 67% against the 75% target" in last[0]
    assert "measure split achieved for the night" in capsys.readouterr().out


def test_a_price_at_the_whole_reply_budget_is_a_bound_not_a_cost_for_a_method(conn, monkeypatch):
    monkeypatch.delenv(model_cost.OWNER_ENV, raising=False)
    spec = _method("best-of:3")["name"]
    huge = model_cost.MAX_MIN * 50
    assert model_cost.weigh_spec(conn, spec, huge, rate=1e9).refused
    got = model_cost.weigh_spec(conn, spec, huge, rate=1e9, bounded=True)
    assert not got.refused and got.gpu_min == huge
    _proposal(conn, "Ornith-1.5-35B-Q4_K_M", model_cost.MAX_GB + 10)
    assert model_cost.weigh_spec(conn, spec, huge, rate=1e9, bounded=True).refused


def test_measure_gain_marks_a_cold_price_as_a_bound_and_a_measured_one_as_a_cost(conn, monkeypatch):
    from harness import measure_gain
    from harness.commands import measure as measure_cmd
    from harness import adopt, holdout, screen
    monkeypatch.setattr(holdout, "for_lane", lambda lane: SimpleNamespace(holdout=[1] * 10))
    monkeypatch.setattr(adopt, "default_for", lambda lane, typed, conn=None: INC)
    monkeypatch.setattr(screen, "candidate_for", lambda lane, name, attaches="", conn=None: name)
    row = _method("best-of:3")

    def priced(source):
        return lambda store, lane, inc, spec: (None, 60.0, 2.0, {"incumbent_source": source, "challenger_source": "incumbent"})
    for source, bound in (("estimated", True), ("floor", True), ("measured", False)):
        monkeypatch.setattr(measure_cmd, "priced", priced(source))
        mins, why = measure_gain.minutes(conn, row, "code")
        assert mins == pytest.approx(20.0) and (why == measure_gain.BOUND_WHY) is bound
    gain = measure_gain.score(measure_gain.Context(conn), row, "code")
    assert gain.bounded is False
