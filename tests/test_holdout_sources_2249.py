"""#2249: a closed lane's candidate case sources are screened offline; only one passing all four is proposed, and no case is written."""
import pytest

from harness import holdout_sources as hs

N = 30
WORDS = " ".join(f"w{i}" for i in range(60))


def _rows(dates=False, text=""):
    return tuple(hs.Row(f"r{i}", f"2024-{1 + i * 11 // N:02d}-{1 + i % 28:02d}" if dates else "", text) for i in range(N))


def _src(rows=None, lic="apache-2.0", kind=hs.HF):
    return hs.Source("hf:o/d" if kind == hs.HF else "gen:x_synth", kind, "code", lic, "answer", "", rows if rows is not None else _rows())


def _draws(rate, n=N, scale=None):
    """n rows, `rate` of them passed; `scale(i)` overrides a row's draws."""
    return {f"r{i}": ([1.0] if i < rate * n else [0.0]) if scale is None else scale(i) for i in range(n)}


def _good(**kw):
    ev = hs.Evidence(_draws(0.6), _draws(0.3), {f"r{i}": 0.0 for i in range(10)}, {f"r{i}": False for i in range(5)}, "weak-model")
    for k, v in kw.items():
        setattr(ev, k, v)
    return ev


def test_a_good_source_is_proposed_with_a_draft():
    res = hs.screen(_src(), _good())
    assert res["state"] == hs.PROPOSED
    assert all(v["status"] == hs.PASS for v in res["screens"].values())
    d = hs.draft(res)
    assert "evals/importers/o_d.py" in d["body"] and "approve by PR" in d["line"]


def test_a_saturated_source_is_rejected():
    res = hs.screen(_src(), _good(incumbent=_draws(1.0)))
    assert res["state"] == hs.REJECTED
    assert res["screens"]["saturation"]["status"] == hs.FAIL and "no headroom" in res["screens"]["saturation"]["why"]


def test_a_source_the_incumbent_fails_throughout_is_rejected():
    assert hs.screen(_src(), _good(incumbent=_draws(0.0)))["screens"]["saturation"]["status"] == hs.FAIL


def test_a_contaminated_source_is_rejected_on_the_pass_rate_by_date():
    old_wins = _draws(0, scale=lambda i: [1.0] if i < N // 2 else [0.0])
    res = hs.screen(_src(_rows(dates=True)), _good(incumbent=old_wins))
    assert res["state"] == hs.REJECTED
    assert res["screens"]["contamination"]["status"] == hs.FAIL and "before" in res["screens"]["contamination"]["why"]


def test_a_contaminated_source_is_rejected_on_the_recall_probe():
    res = hs.screen(_src(), _good(recall={f"r{i}": 0.9 for i in range(10)}))
    assert res["state"] == hs.REJECTED
    assert "verbatim" in res["screens"]["contamination"]["why"]


def test_a_dated_source_the_incumbent_passes_evenly_is_not_contaminated():
    even = _draws(0, scale=lambda i: [1.0] if i % 2 else [0.0])
    assert hs.screen(_src(_rows(dates=True)), _good(incumbent=even))["screens"]["contamination"]["status"] == hs.PASS


def test_a_source_that_does_not_separate_a_weaker_model_is_rejected():
    res = hs.screen(_src(), _good(weaker=_draws(0.6)))
    assert res["state"] == hs.REJECTED and res["screens"]["discrimination"]["status"] == hs.FAIL


def test_a_planted_wrong_answer_that_passes_rejects_the_source():
    res = hs.screen(_src(), _good(planted={"r0": True, "r1": False}))
    assert res["state"] == hs.REJECTED and "planted" in res["screens"]["discrimination"]["why"]


@pytest.mark.gauntlet("a-closed-table-fronting-an-open-set", site="harness/holdout_sources.py:LICENSE_IDS")
def test_an_unlicensed_source_is_rejected():
    assert hs.screen(_src(lic="cc-by-nc-4.0"), _good())["screens"]["licence"]["status"] == hs.FAIL
    assert hs.screen(_src(lic=""), _good())["state"] == hs.REJECTED


def test_a_source_nothing_was_sampled_from_is_pending_never_proposed():
    res = hs.screen(_src())
    assert res["state"] == hs.PENDING and "draft" not in res
    assert res["screens"]["saturation"]["status"] == hs.UNKNOWN


def test_a_generated_source_is_not_contaminated_but_still_needs_headroom():
    assert hs.screen(_src(kind=hs.GEN), _good(recall={}))["state"] == hs.PROPOSED
    assert hs.screen(_src(kind=hs.GEN), _good(incumbent=_draws(1.0)))["state"] == hs.REJECTED


def _ds(name, license_="mit", fields=("question", "answer")):
    return {"id": name, "cardData": {"license": license_, "dataset_info": {"features": [{"name": f} for f in fields]}}, "tags": []}


class _Registry:
    def __init__(self, found):
        self.found, self.asked = found, []

    def __call__(self, query, limit):
        self.asked.append((query, limit))
        return self.found


def test_search_keeps_datasets_with_a_checkable_answer_field_and_reads_only_metadata():
    get = _Registry([_ds("a/with", "apache-2.0"), _ds("a/without", fields=("question", "notes")), _ds("a/with")])
    got = hs.hf_search("code", get=get)
    assert [s.id for s in got] == ["hf:a/with"]
    assert got[0].license == "Apache-2.0" and got[0].answer_field == "answer"
    assert get.asked and all(limit == hs.SEARCH_LIMIT for _, limit in get.asked)


def test_search_offline_reports_nothing(monkeypatch):
    import httpx

    def down(*a, **kw):
        raise httpx.ConnectError("no route")
    monkeypatch.setattr(httpx, "get", down)
    assert hs.hf_search("code") == []


@pytest.mark.gauntlet("a-closed-table-fronting-an-open-set", site="harness/holdout_sources.py:LANE_QUERIES")
def test_a_lane_with_no_query_has_no_hf_candidates():
    get = _Registry([_ds("a/with")])
    assert hs.hf_search("svg", get=get) == [] and not get.asked


@pytest.mark.gauntlet("a-closed-table-fronting-an-open-set", site="harness/holdout_sources.py:LANE_FIELDS")
def test_a_lane_names_its_own_answer_column():
    assert [s.id for s in hs.hf_search("pii", get=_Registry([_ds("a/mask", fields=("source_text", "privacy_mask"))]))] == ["hf:a/mask"]
    assert hs.hf_search("code", get=_Registry([_ds("a/mask", fields=("source_text", "privacy_mask"))])) == []


def test_generators_list_the_case_ids_a_synth_importer_already_put_in_the_exam(tmp_path):
    d = tmp_path / "code" / "code_synth"
    d.mkdir(parents=True)
    for i in range(3):
        (d / f"c{i}.yaml").write_text(f"# header\nid: code-synth-{i}\nprompt: x\n", encoding="utf-8")
    (tmp_path / "code" / "leetcode").mkdir()
    got = hs.generators("code", tmp_path)
    assert [s.id for s in got] == ["gen:code_synth"] and [r.id for r in got[0].rows] == [f"code-synth-{i}" for i in range(3)]


def _gate(*lanes):
    return {"closed": [{"lane": x, "lacks": "20 more holdout cases"} for x in lanes], "down": [], "opened": []}


def _tree(root):
    return sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*") if p.is_file())


def test_propose_covers_only_closed_lanes_and_writes_no_case(tmp_path):
    from evals import importers
    before = _tree(importers.CASES)
    good = _src(kind=hs.GEN)
    sat = hs.Source("hf:o/sat", hs.HF, "code", "mit", "answer", "", _rows())

    def sampler(src):
        return _good() if src is good else _good(incumbent=_draws(1.0))

    got = hs.propose(None, gate=_gate("code"), sampler=sampler, gen=lambda lane: [good], search=lambda lane: [sat])
    assert list(got) == ["code"]
    states = {r["source"]: r["state"] for r in got["code"]["sources"]}
    assert states == {"gen:x_synth": hs.PROPOSED, "hf:o/sat": hs.REJECTED}
    assert got["code"]["sources"][0]["draft"]["title"].startswith("Grow the code holdout")
    assert hs.propose(None, ["tts"], gate=_gate("code"), sampler=sampler, gen=lambda lane: [good], search=lambda lane: []) == {}
    assert _tree(importers.CASES) == before


def test_the_stored_sampler_gives_an_hf_source_no_evidence():
    ev = hs.stored_sampler(None)(_src())
    assert not ev.incumbent and hs.screen(_src(), ev)["state"] == hs.PENDING
