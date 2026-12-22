"""#2511: a reserved share of each cycle's measure window goes to non-model candidates; without the model cap (#2576) it returns to models when unused."""
import pytest

from harness import measure_gain, measure_replay, nonmodel_share
from harness import memory_store as ms
from harness.commands import loop
from harness.commands import measure as measure_cmd

INC = "llamacpp:Ornith-1.5-35B-Q4_K_M"
WINDOW = 180 * 60.0


def _model(n):
    return {"name": f"org/Model-{n}B-GGUF", "lane": "code"}


def _method(head):
    return {"name": f"{head}:{INC}", "lane": "code"}


def _names(rows):
    return [r["name"] for r in rows]


def _price(minutes=120.0):
    return lambda row: minutes


def test_a_queue_of_models_alone_is_unchanged():
    rows = [_model(n) for n in (7, 9, 27)]
    plan = nonmodel_share.reserve(rows, WINDOW, _price(), cap=False)
    assert plan.queue == rows and not plan.reserved and not plan.passed
    assert "returns to models" in plan.lines()[0]


def test_a_method_takes_the_head_and_models_keep_their_order():
    rows = [_model(7), _model(9), _method("best-of:3")]
    plan = nonmodel_share.reserve(rows, WINDOW, _price(), cap=False)
    assert _names(plan.queue) == [_method("best-of:3")["name"], _model(7)["name"], _model(9)["name"]]
    assert [(r["name"], kind) for r, kind, _ in plan.reserved] == [(_method("best-of:3")["name"], "method")]


def test_the_share_is_spent_by_minutes_and_the_rest_are_passed_over_in_place():
    rows = [_model(7), _method("plan"), _method("deepen"), _model(9)]
    plan = nonmodel_share.reserve(rows, WINDOW, _price(), share=0.25, cap=False)
    assert _names(plan.queue) == [rows[1]["name"], rows[0]["name"], rows[2]["name"], rows[3]["name"]]
    assert [r["name"] for r, _ in plan.passed] == [rows[2]["name"]]
    assert any("passed over" in x and rows[2]["name"] in x for x in plan.lines())
    wide = nonmodel_share.reserve(rows, 360 * 60.0, _price(), share=0.5, cap=False)
    assert [r["name"] for r, _, _ in wide.reserved] == [rows[1]["name"], rows[2]["name"]]


def test_a_share_the_methods_do_not_use_returns_to_models():
    rows = [_model(7), _method("plan")]
    plan = nonmodel_share.reserve(rows, 360 * 60.0, _price(10.0), share=0.5, cap=False)
    assert plan.unused_s == pytest.approx(360 * 60 * 0.5 - 600)
    assert any("returned to models" in x for x in plan.lines())
    assert _names(plan.queue)[1:] == [_model(7)["name"]]


def test_a_zero_share_reserves_nothing():
    rows = [_model(7), _method("plan")]
    plan = nonmodel_share.reserve(rows, WINDOW, _price(), share=0.0, cap=False)
    assert plan.queue == rows and [r["name"] for r, _ in plan.passed] == [rows[1]["name"]]


def test_a_new_kind_declared_by_predicate_joins_the_share(monkeypatch):
    monkeypatch.setattr(nonmodel_share, "KINDS", dict(nonmodel_share.KINDS))
    nonmodel_share.declare("harness", lambda row: row.get("kind") == "harness")
    rows = [_model(7), {"name": "wf-triage", "lane": "code", "kind": "harness"}]
    plan = nonmodel_share.reserve(rows, WINDOW, _price(), cap=False)
    assert [(r["name"], kind) for r, kind, _ in plan.reserved] == [("wf-triage", "harness")]
    assert nonmodel_share.kind_of(_model(7)) == ""


def test_the_share_is_a_registered_knob():
    from harness import knobs
    assert nonmodel_share.KNOB in knobs.KNOBS


@pytest.fixture
def conn(tmp_path):
    c = ms.connect()
    yield c
    c.close()


@pytest.fixture
def priced(monkeypatch):
    monkeypatch.setattr(measure_gain, "minutes", lambda conn, row, lane: (120.0, ""))
    monkeypatch.setattr(measure_gain, "incumbent_rates", lambda conn, lane: {})


def _queue(conn, rows, monkeypatch, said):
    monkeypatch.setattr(measure_cmd, "measurable", lambda store, top, want="", **kw: list(rows))
    return loop.measure_queue(conn, "", 0, room=lambda r: (True, None, ""), slots=0, say=said.append)


def test_the_measure_step_puts_a_method_at_the_head_and_says_the_slot(conn, priced, monkeypatch):
    rows = [_model(27), _model(9), _method("best-of:3")]
    said: list[str] = []
    monkeypatch.setattr(nonmodel_share, "SHARE", 0.25)
    got = _queue(conn, rows, monkeypatch, said)
    assert got[0]["name"] == _method("best-of:3")["name"]
    assert sorted(_names(got)) == sorted(_names(rows))
    assert any("nonmodel share" in s for s in said) and any("reserved:" in s and "best-of:3" in s for s in said)


def test_the_measure_step_with_models_only_keeps_the_gain_order(conn, priced, monkeypatch):
    rows = [_model(27), _model(9)]
    said: list[str] = []
    monkeypatch.setattr(nonmodel_share, "SHARE", 0.0)
    base = _names(_queue(conn, rows, monkeypatch, said))
    monkeypatch.setattr(nonmodel_share, "SHARE", 0.25)
    assert _names(_queue(conn, rows, monkeypatch, said)) == base
    assert any("stays idle" in s for s in said)


def test_measure_order_shows_the_reserved_slot(conn, priced, monkeypatch):
    rows = [_model(27), _method("plan")]
    monkeypatch.setattr(measure_replay, "survivors_at", lambda c, at: rows)
    lines = measure_replay.today(conn, head=0)
    assert any(x.startswith("nonmodel share") for x in lines)
    first = [x for x in lines if x.lstrip()[:2] == "1."][0]
    assert "[reserved method]" in first and "plan:" in first


def _ctx(runs):
    return measure_gain.Context(None, None, runs, None)


def _run(name, gained, lost, lane="code"):
    return measure_gain.Comparison(1, lane, name, gained, lost, gained + lost + 10, 0.0)


def test_a_method_prior_is_the_other_methods_paired_history_not_the_model_prior():
    ctx = _ctx([_run(f"deepen:{INC}", 30, 10), _run(f"plan:{INC}", 5, 5)])
    mean, why = measure_gain.method_prior(ctx, f"best-of:3:{INC}", "code")
    assert mean == pytest.approx(20 / 70) and "method pool" in why and mean != measure_gain.PRIOR_MEAN
    assert measure_gain.method_prior(ctx, "org/Model-9B", "code") == (measure_gain.PRIOR_MEAN, "")


def test_a_method_with_no_paired_history_starts_neutral():
    mean, why = measure_gain.method_prior(_ctx([]), f"best-of:3:{INC}", "code")
    assert mean == measure_gain.METHOD_PRIOR_MEAN and why == "method neutral"


def test_a_method_is_priced_off_its_own_history_in_score(conn, priced):
    ctx = measure_gain.context(conn)
    ctx.pools[("best-of", "code")] = (0.25, "method pool test")
    by_method = measure_gain.score(ctx, _method("best-of:3"), "code")
    by_model = measure_gain.score(measure_gain.context(conn), _model(9), "code")
    assert by_method.mean > by_model.mean and by_method.prior == "method pool test" and by_model.prior == ""


def test_a_method_passed_over_for_lack_of_share_is_a_cut_not_a_drop(conn, priced, monkeypatch):
    from harness import cuts
    rows = [_model(27), _method("best-of:3"), _method("plan")]
    monkeypatch.setattr(nonmodel_share, "SHARE", 0.25)
    got = _queue(conn, rows, monkeypatch, [])
    assert sorted(_names(got)) == sorted(_names(rows))
    cut = conn.execute(f"SELECT dropped, kept FROM {cuts.TABLE} WHERE knob = ?", (nonmodel_share.KNOB,)).fetchall()
    assert [(c["dropped"], c["kept"]) for c in cut] == [(1, 1)]
