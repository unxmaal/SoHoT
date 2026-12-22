"""#2576: non-model candidates hold the majority of the measure window, models are capped and weighed by cost, the split is logged."""
import sqlite3

import pytest

from harness import model_cost, nonmodel_share
from harness import memory_store as ms
from harness.commands import loop as loop_cmd
from harness.commands import measure as measure_cmd
from tests.test_resume_813 import _sweep

INC = "llamacpp:Ornith-1.5-35B-Q4_K_M"
WINDOW = 180 * 60.0


def _model(n):
    return {"name": f"org/Model-{n}B-GGUF", "lane": "code"}


def _method(head):
    return {"name": f"{head}:{INC}", "lane": "code"}


def _names(rows):
    return [r["name"] for r in rows]


def _price(minutes=30.0):
    return lambda row: minutes


def test_the_default_share_is_the_majority():
    assert nonmodel_share.SHARE > 0.5


def test_non_model_rows_take_the_majority_of_a_walked_window():
    from harness import measure_replay
    rows = [_model(n) for n in (7, 9, 14, 27)] + [_method(h) for h in ("plan", "deepen", "best-of:3", "trace")]
    plan = nonmodel_share.reserve(rows, WINDOW, _price(30.0))
    taken, _ = measure_replay.walk(plan.queue, WINDOW, _price(30.0))
    got = measure_replay.split(taken)
    assert got["method"] / sum(got.values()) > 0.5 and got.get("model", 0.0) <= WINDOW * (1 - nonmodel_share.SHARE) + 30 * 60


def test_models_are_capped_and_a_short_non_model_queue_does_not_grow_the_cap():
    models = [_model(n) for n in (7, 9, 14, 27, 30)]
    short = nonmodel_share.reserve(models + [_method("plan")], WINDOW, _price(30.0))
    none = nonmodel_share.reserve(models, WINDOW, _price(30.0))
    cap = (1 - nonmodel_share.SHARE) * WINDOW / 60
    assert len(short.models) == len(none.models) == 2 and cap == 45
    assert len(none.past_cap) == 3 and _names(none.queue) == _names(models[:2])
    assert any("stays idle" in x for x in none.lines()) and any("past the cap" in x for x in none.lines())
    old = nonmodel_share.reserve(models + [_method("plan")], WINDOW, _price(30.0), share=0.25, cap=False)
    assert len(old.queue) == 6


def test_the_unused_share_is_left_idle_not_handed_to_models():
    plan = nonmodel_share.reserve([_method("plan")] + [_model(n) for n in (7, 9, 14)], WINDOW,
                                  lambda r: 10.0 if nonmodel_share.kind_of(r) else 30.0)
    assert plan.unused_s > 0 and len(plan.models) == 2
    assert any("left idle" in x for x in plan.lines())


def test_the_next_non_model_row_goes_ahead_of_every_model():
    rows = [_model(7), _method("plan"), _method("deepen"), _model(9)]
    plan = nonmodel_share.reserve(rows, 60 * 60.0, _price(40.0), share=0.5)
    assert _names(plan.queue)[:2] == [rows[1]["name"], rows[2]["name"]]
    assert [r["name"] for r, _ in plan.passed] == [rows[2]["name"]]


def _cost(**kw):
    base = dict(name="m", size_gb=10.0, fetch_min=0.0, gpu_min=20.0)
    return model_cost.Cost(**{**base, **kw})


def test_a_model_over_a_ceiling_is_refused_without_a_prior_or_an_owner():
    big, small = _model(70), _model(7)
    weigh = lambda r: _cost(name=r["name"], over="70 GB on disk") if r is big else _cost(name=r["name"])  # noqa: E731
    plan = nonmodel_share.reserve([big, small], WINDOW, _price(10.0), weigh=weigh)
    assert _names(plan.queue) == [small["name"]] and [r["name"] for r, _ in plan.refused] == [big["name"]]
    assert any("model refused" in x for x in plan.lines())


def test_a_lifted_ceiling_keeps_the_model_and_a_paused_run_is_never_refused():
    big, other = _model(70), _model(72)
    lifted = lambda r: _cost(name=r["name"], over="70 GB", lifted="owner request")  # noqa: E731
    assert _names(nonmodel_share.reserve([big], WINDOW, _price(10.0), weigh=lifted).queue) == [big["name"]]
    refused = lambda r: _cost(name=r["name"], over="70 GB")  # noqa: E731
    plan = nonmodel_share.reserve([big, other], WINDOW, _price(10.0), weigh=refused, exempt={big["name"]})
    assert _names(plan.queue) == [big["name"]]


@pytest.fixture
def conn(tmp_path):
    c = ms.connect()
    yield c
    c.close()


def _proposal(conn, name, gb):
    conn.execute("INSERT INTO proposals (name, lane, size_bytes, first_seen, last_seen) VALUES (?, 'code', ?, 0, 0)", (name, int(gb * model_cost.GIB)))


def test_weigh_reads_size_prices_the_fetch_and_names_the_ceiling(conn, monkeypatch):
    _proposal(conn, "org/Big-70B", 80)
    _proposal(conn, "org/Small-7B", 5)
    monkeypatch.delenv(model_cost.OWNER_ENV, raising=False)
    big = model_cost.weigh(conn, "org/Big-70B", 30.0, rate=100e6)
    assert big.size_gb == pytest.approx(80) and big.fetch_min == pytest.approx(80 * 1024 ** 3 / 100e6 / 60)
    assert big.refused and "GB on disk" in big.over and "ceiling" in big.over
    assert not model_cost.weigh(conn, "org/Small-7B", 30.0, rate=100e6).refused
    assert model_cost.weigh(conn, "org/Unsized", None).size_gb is None


def test_weigh_lifts_a_ceiling_for_a_strong_prior_and_for_the_owner(conn, monkeypatch):
    _proposal(conn, "org/Big-70B", 80)
    monkeypatch.delenv(model_cost.OWNER_ENV, raising=False)
    assert model_cost.weigh(conn, "org/Big-70B", 30.0, posterior=model_cost.STRONG_POSTERIOR - 0.01, rate=1e9).refused
    strong = model_cost.weigh(conn, "org/Big-70B", 30.0, posterior=model_cost.STRONG_POSTERIOR, rate=1e9)
    assert not strong.refused and "strong prior" in strong.lifted
    monkeypatch.setenv(model_cost.OWNER_ENV, "org/Other, org/Big-70B")
    assert model_cost.weigh(conn, "org/Big-70B", 30.0, rate=1e9).lifted == "owner request"


def _download(conn, name, machine):
    pid = conn.execute("SELECT id FROM proposals WHERE name = ?", (name,)).fetchone()[0]
    conn.execute("INSERT INTO downloads (proposal_id, repo, kind, path, origin, bytes, complete, state, machine_id, started_at, finished_at) "
                 "VALUES (?, ?, 'hub', '/x', 'fetch', 1000, 1, 'complete', ?, 0, 10)", (pid, name, machine))


def _other(conn):
    return ms.remember_machine(conn, {"fingerprint": "Mac14,12/macOS/arm64", "hw_model": "Mac14,12", "os": "macOS", "arch": "arm64"})


SCOPE = "a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null"


@pytest.mark.gauntlet(SCOPE, site="harness/model_cost.py:fetched:downloads")
def test_a_fetched_model_has_no_fetch_left_to_pay_only_on_the_machine_that_holds_it(conn):
    _proposal(conn, "org/Big-70B", 80)
    here = ms.remember_machine(conn)
    _download(conn, "org/Big-70B", _other(conn))
    assert not model_cost.fetched(conn, "org/Big-70B")
    _download(conn, "org/Big-70B", here)
    assert model_cost.fetched(conn, "org/Big-70B") and model_cost.weigh(conn, "org/Big-70B", 5.0, rate=1e6).fetch_min == 0.0


@pytest.mark.gauntlet(SCOPE, site="harness/model_cost.py:fetch_bps:downloads")
def test_the_fetch_rate_reads_this_machines_downloads_not_another_machines(conn):
    _proposal(conn, "org/Big-70B", 80)
    here = ms.remember_machine(conn)
    _download(conn, "org/Big-70B", _other(conn))
    assert model_cost.fetch_bps(conn) == model_cost.FETCH_BPS
    _download(conn, "org/Big-70B", here)
    assert model_cost.fetch_bps(conn) == pytest.approx(100.0)


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/model_cost.py:size_gb:except")
def test_a_failed_size_read_is_not_the_same_as_a_listing_with_no_size(conn):
    _proposal(conn, "org/Unsized", 0)
    nothing = model_cost.weigh(conn, "org/Unsized", None)
    assert nothing.size_gb is None and nothing.unread == "" and "size unknown" in nothing.line()

    class Broken:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("no such table: proposals")
    failed = model_cost.weigh(Broken(), "org/Unsized", None)
    assert failed.size_gb is None and "OperationalError" in failed.unread and "size unreadable" in failed.line()
    with pytest.raises(sqlite3.OperationalError):
        model_cost.size_gb(Broken(), "org/Unsized")


def test_the_ceilings_are_registered_knobs():
    from harness import knobs
    for name in ("measure_model_max_gb", "measure_model_max_min", "measure_model_strong_posterior"):
        assert name in knobs.KNOBS


def test_the_split_line_gives_time_by_kind_against_the_target():
    split = nonmodel_share.Split()
    split.add(_method("plan"), 1800)
    split.add(_model(9), 600)
    line = split.line()
    assert "method 30 min (75%)" in line and "model 10 min (25%)" in line and "non-model 75% against the 75% target" in line
    assert "nothing measured" in nonmodel_share.Split().line()


def test_the_measure_step_logs_the_split_it_achieved(monkeypatch, capsys):
    now = [0.0]
    took = {"plan": 1200.0, "org/Model-9B-GGUF": 600.0}

    def measure(a, row, sweep=None):
        now[0] += took[row["name"].split(":")[0]]
        return 0
    monkeypatch.setattr(measure_cmd, "_measure_and_adopt", measure)
    monkeypatch.setattr(loop_cmd, "_beat", lambda *a, **k: None)
    sweep = _sweep()
    sweep.clock = lambda: now[0]
    loop_cmd._measure_all(None, [_method("plan"), _model(9)], sweep, [], room=lambda r: (True, None, ""))
    said = [x for x in sweep.lines if x.startswith("measure split achieved")]
    assert said and "method 20 min (67%)" in said[0] and "model 10 min (33%)" in said[0]
    assert "measure split achieved" in capsys.readouterr().out


def test_a_refused_model_and_one_past_the_cap_are_each_a_recorded_cut(conn):
    from harness import cuts
    big, a, b = _model(70), _model(7), _model(9)
    weigh = lambda r: _cost(name=r["name"], over="70 GB", knobs=("measure_model_max_gb",)) if r is big else _cost(name=r["name"])  # noqa: E731
    nonmodel_share.reserve([big, a, b], 60 * 60.0, _price(20.0), weigh=weigh, conn=conn)
    got = {r["knob"]: (r["dropped"], r["kept"]) for r in conn.execute(f"SELECT knob, dropped, kept FROM {cuts.TABLE}")}
    assert got["measure_model_max_gb"] == (1, 1) and got["measure_model_strong_posterior"] == (1, 1)
    assert got["measure_nonmodel_share"][0] == 1


def test_a_zero_share_turns_the_split_and_the_cap_off():
    rows = [_model(n) for n in (7, 9, 14, 27, 30)] + [_method("plan")]
    plan = nonmodel_share.reserve(rows, WINDOW, _price(30.0), share=0.0)
    assert sorted(_names(plan.queue)) == sorted(_names(rows)) and not plan.past_cap and not plan.refused
