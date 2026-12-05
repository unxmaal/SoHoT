"""#2287: a code candidate is refused before fetch on public evidence: a published score, a size ratio no stored verdict has beaten, a lost base."""
import pytest

from harness import family, prefilter, prior_replay, public_prior as pp, rank
from harness import memory_store as ms
from harness.commands import discover_why
from tests.test_final_look_2101 import _look, _rows, code_lane  # noqa: F401  (code_lane patches the holdout split)

INC = "llamacpp:Ornith-1.5-35B-Q4_K_M"
SCORES = {"swe_bench_verified": {"ornith-1.5-35b": 79.0, "qwen3.6-35b": 73.4, "qwen3.5-9b": 53.2}}


@pytest.fixture(autouse=True)
def incumbent(monkeypatch):
    monkeypatch.setattr(rank, "incumbents", lambda conn: {"code": INC})


def _ctx(trials=(), standing=None):
    return pp.Context(incumbent=INC, scores=SCORES, trials=list(trials), standing=standing, as_of="2026-12-02")


def _row(name, parents=(), **kw):
    return {"name": name, "resolved": name, "lane": "code", "description": "", "card_tags": "",
            "parents": [(p, k) for p, k in parents], **kw}


def _store(c, name, parents=(), lane="code"):
    ms.record(c, ms.Seen(name=name, source="t", lane=lane, kind="weights", resolved=name))
    pid = c.execute("SELECT id FROM proposals WHERE name = ?", (name,)).fetchone()[0]
    for p, k in parents:
        c.execute("INSERT OR IGNORE INTO lineage (proposal_id, parent, kind) VALUES (?, ?, ?)", (pid, p, k))
    c.commit()


def _paired(c, name, outcome, detail="does not beat the incumbent", parents=()):
    _store(c, name, parents)
    ms.decide(c, name, outcome, tier=ms.ADOPT, reason="candidate", detail=f"code: {detail}")


def test_canary_a_strong_model_passes_and_a_weak_finetune_is_refused():
    strong = pp.prior(_row("Qwen/Qwen3.6-35B-A3B"), _ctx())
    weak = pp.prior(_row("someone/Qwen3.5-9B-Uncensored", [("Qwen/Qwen3.5-9B", "finetune")]), _ctx())
    assert not strong.refuse
    assert weak.refuse and weak.tier == pp.SCORE and "inherited from Qwen/Qwen3.5-9B" in weak.why and "2026-12-02" in weak.why


def test_a_finetune_that_claims_a_coding_gain_does_not_inherit_its_base_score():
    claimed = _row("someone/Qwen3.5-9B-Coder", [("Qwen/Qwen3.5-9B", "finetune")], description="up 6 points on LiveCodeBench")
    quant = _row("someone/Qwen3.5-9B-GGUF", [("Qwen/Qwen3.5-9B", "quantized")], description="up 6 points on LiveCodeBench")
    assert not pp.prior(claimed, _ctx()).refuse
    assert pp.prior(quant, _ctx()).refuse


def test_the_incumbents_own_builds_and_other_lanes_pass():
    assert not pp.prior(_row("bartowski/Ornith-1.5-35B-A3B-GGUF"), _ctx()).refuse
    assert not pp.prior(_row("Qwen/Qwen3.5-9B", lane="image"), _ctx(), lane="image").refuse


def test_an_owner_request_overrides_and_says_what_would_have_refused():
    got = pp.prior(_row("Qwen/Qwen3.5-9B"), _ctx(), override=True)
    assert not got.refuse and got.overridden and got.tier == pp.SCORE


def test_size_refuses_only_after_enough_stored_losses_and_no_win_at_or_below_it():
    small = _row("acme/Tiny-3B")
    losses = [(f"l{i}", 0.1, False) for i in range(pp.MIN_LOSSES)]
    assert pp.prior(small, _ctx(losses)).tier == pp.SIZE
    assert not pp.prior(small, _ctx(losses[:-1])).refuse
    assert not pp.prior(small, _ctx(losses + [("w", 0.15, True)])).refuse
    assert not pp.prior(_row("acme/Mid-20B"), _ctx([(f"l{i}", 0.57, False) for i in range(9)])).refuse


def test_lineage_inherits_a_lost_base_unless_the_family_won_or_the_card_claims_a_gain(tmp_path):
    c = ms.connect()
    _paired(c, "Qwen/Qwen3-8B", "declined")
    ctx = pp.context(c)
    ft = _row("x/Qwen3-8B-Chat", [("Qwen/Qwen3-8B", "finetune")])
    assert pp.prior(ft, ctx).tier == pp.LINEAGE
    assert not pp.prior(_row("x/Qwen3-8B-Chat", [("Qwen/Qwen3-8B", "finetune")], description="SWE-bench 40"), ctx).refuse
    assert not pp.prior(_row("Qwen/Qwen3-8B"), ctx.without("zzz")).tier == pp.LINEAGE
    _paired(c, "x/Qwen3-8B-Won", "measured", parents=[("Qwen/Qwen3-8B", "finetune")])
    assert not pp.prior(ft, pp.context(c)).refuse
    c.close()


def test_the_prefilter_holds_a_refused_candidate_and_records_it_for_discover_why(tmp_path):
    c = ms.connect()
    _store(c, "someone/Qwen3.5-9B-Uncensored", [("Qwen/Qwen3.5-9B", "finetune")])
    rows = [_row("someone/Qwen3.5-9B-Uncensored", [("Qwen/Qwen3.5-9B", "finetune")]),
            _row("Qwen/Qwen3.6-35B-A3B")]
    ev = _ctx()
    why = [pp.prior(r, ev) for r in rows]
    assert [w.refuse for w in why] == [True, False]
    prefilter.record(c, {rows[0]["name"]: (prefilter.PRIOR, why[0].said())})
    got = discover_why._store("someone/Qwen3.5-9B-Uncensored", str(ms.db_path()))
    assert got["prefilter"].startswith("prefilter: prior: score: published swe_bench_verified")
    c.close()


@pytest.mark.gauntlet("state-is-whichever-row-came-last", site="harness/commands/discover_why.py:_store")
def test_discover_why_shows_the_newest_prefilter_verdict(tmp_path):
    c = ms.connect()
    _store(c, "org/m-9B")
    prefilter.record(c, {"org/m-9B": (prefilter.PRIOR, "score: first")})
    prefilter.record(c, {"org/m-9B": (prefilter.PRIOR, "score: second")})
    assert discover_why._store("org/m-9B", str(ms.db_path()))["prefilter"].endswith("score: second")
    c.close()


def test_override_is_recorded_once_by_the_prefilter(tmp_path):
    c = ms.connect()
    _store(c, "org/m-9B")
    prefilter.record(c, {}, {"org/m-9B": "score: trails"})
    got = discover_why._store("org/m-9B", str(ms.db_path()))["prefilter"]
    assert "overridden by an owner request" in got and "score: trails" in got
    c.close()


def test_replay_refuses_none_that_looked_ahead_when_a_win_stands_in_its_size_band(tmp_path):
    c = ms.connect()
    for i in range(pp.MIN_LOSSES + 1):
        _paired(c, f"org/Small{i}-3B", "declined", "futility: look 1 at 9/9 holdout cells: 0 gained, 9 lost")
    _paired(c, "org/Winner-3B", "measured", "won the holdout")
    _paired(c, "org/Ahead-3B", "declined", "futility: look 1 at 9/9 holdout cells: 9 gained, 2 lost")
    for n in ("org/Small0-3B", "org/Ahead-3B"):
        _read_only_verdict(c, n, "screen", "screened")
    got = prior_replay.replay(c, days=0, ctx=pp.context(c))
    assert got["considered"] == 8 and got["fetched"] == 2
    assert got["promising"] == 1 and got["refused_promising"] == []
    assert "org/Ahead-3B" not in {r["name"] for r in got["refused"]}
    c.close()


def test_replay_reports_a_lone_outlier_it_could_not_have_predicted(tmp_path):
    c = ms.connect()
    for i in range(pp.MIN_LOSSES + 1):
        _paired(c, f"org/Small{i}-3B", "declined", "futility: look 1 at 9/9 holdout cells: 0 gained, 9 lost")
    _paired(c, "org/Ahead-3B", "declined", "futility: look 1 at 9/9 holdout cells: 9 gained, 2 lost")
    got = prior_replay.replay(c, days=0, ctx=pp.context(c))
    assert [r["name"] for r in got["refused_promising"]] == ["org/Ahead-3B"]
    c.close()


def _open_prefilter(monkeypatch):
    from harness import fetching, memory
    monkeypatch.setattr(fetching, "runnable_gap", lambda conn, row: None)
    monkeypatch.setattr(fetching, "have", lambda target, conn=None: True)
    monkeypatch.setattr(memory, "standing_gb", lambda: 100.0)
    monkeypatch.setattr(memory, "pinned_gb", lambda: 0.0)


def test_split_holds_the_weak_candidate_and_lets_an_owner_request_through(tmp_path, monkeypatch):
    _open_prefilter(monkeypatch)
    c = ms.connect()
    weak = _row("someone/Qwen3.5-9B-Uncensored", [("Qwen/Qwen3.5-9B", "finetune")], size_bytes=1 << 30)
    strong = _row("Qwen/Qwen3.6-35B-A3B", size_bytes=1 << 30)
    kept, held = prefilter.split(c, [weak, strong])
    assert [r["name"] for r in kept] == ["Qwen/Qwen3.6-35B-A3B"]
    assert held[weak["name"]][0] == prefilter.PRIOR
    passed = {}
    kept, held = prefilter.split(c, [{**weak, "owner_requested": True}, strong], overridden=passed)
    assert len(kept) == 2 and held == {} and "score" in passed[weak["name"]]
    c.close()


def test_the_labs_feed_sights_a_recent_base_release_and_skips_quants_and_old_ones(tmp_path):
    from harness import labs
    now = 1_800_000_000.0
    day = lambda n: __import__("datetime").datetime.fromtimestamp(now - n * 86400, __import__("datetime").timezone.utc).isoformat()
    feed = {"Qwen": [{"id": "Qwen/Qwen9-40B", "pipeline_tag": "text-generation", "createdAt": day(2)},
                     {"id": "Qwen/Qwen9-40B-GGUF", "pipeline_tag": "text-generation", "createdAt": day(2)},
                     {"id": "Qwen/Qwen8-40B", "pipeline_tag": "text-generation", "createdAt": day(90)},
                     {"id": "Qwen/Qwen-Image-9", "pipeline_tag": "text-to-image", "createdAt": day(1)}]}
    c = ms.connect()
    got = labs.sweep(c, get=lambda url, params: feed.get(params["author"], []), now=now, force=True)
    assert [s.name for s in got] == ["Qwen/Qwen9-40B"]
    assert c.execute("SELECT source FROM sightings").fetchone()[0] == labs.SOURCE
    assert ms.source_row(c, labs.SOURCE)["last_status"] == "ok"
    c.close()


def test_a_labs_sweep_with_no_fixture_cannot_reach_the_hub(tmp_path):
    from harness import labs
    c = ms.connect()
    assert labs.sweep(c, force=True) == []
    assert "asked a real registry" in ms.source_row(c, labs.SOURCE)["last_error"]
    c.close()


def _read_only_verdict(c, name, tier, outcome, detail="", event="", lane=""):
    c.execute("INSERT INTO verdicts (proposal_id, outcome, tier, detail, event, lane, decided_at) "
              "SELECT id, ?, ?, ?, ?, ?, ? FROM proposals WHERE name = ?", (outcome, tier, detail, event, lane, 9e9, name))
    c.commit()


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/commands/discover_why.py:_store:verdicts")
def test_discover_why_reads_only_the_named_proposals_prefilter_event(tmp_path):
    c = ms.connect()
    _store(c, "org/a-9B")
    _store(c, "org/b-9B")
    prefilter.record(c, {"org/b-9B": (prefilter.PRIOR, "score: another model's")})
    _read_only_verdict(c, "org/a-9B", "fetch", "queued", "prefilter: looks like a hold but is not the event")
    assert discover_why._store("org/a-9B", str(ms.db_path()))["prefilter"] == ""
    assert "another model's" in discover_why._store("org/b-9B", str(ms.db_path()))["prefilter"]
    c.close()


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/public_prior.py:context:verdicts")
def test_the_learned_size_prior_reads_only_the_lanes_own_paired_verdicts(tmp_path):
    c = ms.connect()
    for lane, n in (("code", 2), ("image", 3)):
        for i in range(n):
            _store(c, f"org/{lane}{i}-3B", lane=lane)
            ms.decide(c, f"org/{lane}{i}-3B", "declined", tier=ms.ADOPT, reason="candidate", lane=lane, detail="lost")
    assert sorted(t[0] for t in pp.context(c).trials) == ["org/code0-3B", "org/code1-3B"]
    c.close()


def _lane_store(c):
    _store(c, "org/c-9B")
    _store(c, "org/i-9B", lane="image")
    for n in ("org/c-9B", "org/i-9B"):
        _read_only_verdict(c, n, "screen", "screened")


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/prior_replay.py:_rows:verdicts")
@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/prior_replay.py:replay:verdicts")
def test_replay_considers_and_counts_fetches_of_the_code_lane_only(tmp_path):
    c = ms.connect()
    _lane_store(c)
    got = prior_replay.replay(c, days=1, now=9e9, ctx=_ctx())
    assert (got["considered"], got["fetched"]) == (1, 1)
    c.close()


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/prior_replay.py:_first_look:verdicts")
@pytest.mark.gauntlet("a-decision-read-back-out-of-a-sentence-the-code-wrote", site="harness/prior_replay.py:_first_look:detail")
def test_the_replays_first_look_reads_what_the_looks_writer_wrote_for_that_proposal(tmp_path):
    text = _look(_rows(40, gained=8, lost=6))[0].text
    c = ms.connect()
    _store(c, "org/c-9B")
    _store(c, "org/d-9B")
    _read_only_verdict(c, "org/c-9B", "adopt", "declined", f"code: futility: {text}")
    _read_only_verdict(c, "org/d-9B", "adopt", "declined", "code: futility: look 1 at 9/9 holdout cells: 0 gained, 9 lost")
    pid = c.execute("SELECT id FROM proposals WHERE name = 'org/c-9B'").fetchone()[0]
    assert prior_replay._first_look(c, pid) == (8, 6)
    c.close()
