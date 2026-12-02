"""#2257: a night job samples pending holdout sources through the incumbent and a weaker reference, and a source that passes is raised to the owner."""
import json
import types

import pytest

from harness import holdout_sample as hsm
from harness import holdout_sources as hs
from harness import needs_you, owner_actions
from harness import workqueue as wq

N = 30
PASSAGE = " ".join(f"w{i}" for i in range(60))
SRC = hs.Source("hf:org/logs", hs.HF, "extract", "apache-2.0", "answer", "https://example.invalid/org/logs")


def _raw(n=N):
    return [{"question": f"what is item {i}?", "context": f"{PASSAGE} ans{i}", "answer": [f"ans{i}"]} for i in range(n)]


def _fetch(src, n=None):
    return _raw(N)[: n or N]


def _idx(case):
    return int(case.id.rsplit("-", 1)[1])


def _ask(spec, case):
    return int(_idx(case) % 10 < (3 if spec == hs.reference_for("extract").spec else 7))


def _probe(model):
    return (lambda m, prompt: ""), model


def _drawn(src=SRC, **kw):
    return hsm.sample(src, incumbent="incumbent", weaker=hs.reference_for("extract").spec, fetch=_fetch, ask=_ask, probe=_probe, fallback="probe-model", **kw)


def _propose(by_lane):
    gate = {"closed": [{"lane": lane, "lacks": "holdout cases"} for lane in by_lane]}
    return lambda conn, **kw: hs.propose(conn, gate=gate, search=lambda lane: by_lane[lane], gen=lambda lane: [], **kw)


def _night(by_lane, calls=None, fetch=_fetch, **kw):
    from harness import memory_store as ms

    def draw(src, **k):
        if calls is not None:
            calls.append(src.id)
        return hsm.sample(src, fetch=fetch, ask=_ask, probe=_probe, **k)
    conn = ms.connect()
    try:
        args = {"propose": _propose(by_lane), "draw_one": draw, "gate": lambda c: (True, "idle"), "refuse": lambda c: ""}
        return hsm.night(conn, **{**args, **kw})
    finally:
        conn.close()


def test_rows_come_from_the_rows_api_of_the_first_split_and_never_more_than_asked():
    seen = []

    def get(url, params):
        seen.append((url.rsplit("/", 1)[1], params))
        if url.endswith("/splits"):
            return {"splits": [{"config": "c", "split": "test"}, {"config": "c", "split": "train"}]}
        return {"rows": [{"row": r} for r in _raw(params["length"])]}
    got = hsm.fetch_rows(SRC, 7, get)
    assert len(got) == 7
    assert seen[1][1]["length"] == 7 and seen[1][1]["split"] == "test" and seen[1][1]["offset"] == 0
    assert hsm.fetch_rows(SRC, 5, lambda url, params: {"splits": []}) == []


def test_extract_and_pii_rows_become_cases_the_loader_accepts_and_unscorable_rows_are_dropped(tmp_path):
    raw = _raw(3) + [{"question": "q", "context": "c", "answer": []}]
    cases = hsm.load(hsm.write_cases(SRC, raw, tmp_path / "e"))
    assert [c.id for c, _ in cases] == [f"hf-hf-org-logs-000{i}" for i in range(3)]
    assert cases[0][0].assertions["equals"] == ["ans0"] and cases[0][0].context.endswith("ans0")
    pii = hs.Source("hf:org/pii", hs.HF, "pii", "mit", "privacy_mask")
    rows = [{"source_text": "Call Ann Lee at 555-0101 today.", "privacy_mask": [{"value": "Ann Lee"}, {"value": "555-0101"}]},
            {"source_text": "Ann met Ann.", "privacy_mask": [{"value": "Ann"}]}]
    got = hsm.load(hsm.write_cases(pii, rows, tmp_path / "p"))
    assert len(got) == 1 and got[0][0].assertions["pii"] == ["Ann Lee", "555-0101"]
    assert hsm.write_cases(hs.Source("hf:o/v", hs.HF, "video", "mit", "answer"), raw, tmp_path / "v") == []


def test_a_sample_draws_the_incumbent_the_reference_a_planted_answer_and_a_recall_probe():
    got = _drawn(now=1000.0)
    assert len(got["rows"]) == N and len(got["incumbent"]) == N and len(got["weaker"]) == N
    assert sum(v[0] for v in got["incumbent"].values()) == 21 and sum(v[0] for v in got["weaker"].values()) == 9
    assert set(got["planted"].values()) == {False} and set(got["recall"].values()) == {0.0}
    assert got["probe_model"] == "incumbent" and got["at"] == 1000.0
    assert hsm.probe_model("pii-regex", "probe-model") == "probe-model"


def test_the_screens_read_a_sample_and_a_source_that_passes_them_all_is_proposed():
    res = hs.screen(SRC, hsm.evidence(_drawn()))
    assert res["state"] == hs.PROPOSED, res["screens"]


def test_a_reference_that_scores_as_well_as_the_incumbent_fails_discrimination():
    sample = _drawn()
    sample["weaker"] = sample["incumbent"]
    res = hs.screen(SRC, hsm.evidence(sample))
    assert res["screens"]["discrimination"]["status"] == hs.FAIL and res["state"] == hs.REJECTED


def test_a_reference_with_draws_on_too_few_shared_rows_leaves_discrimination_pending():
    sample = _drawn()
    sample["weaker"] = dict(list(sample["weaker"].items())[:5])
    assert hs.screen(SRC, hsm.evidence(sample))["screens"]["discrimination"]["status"] == hs.UNKNOWN


def test_the_lane_runner_gives_a_draw_and_a_model_that_never_ran_gives_none(monkeypatch, tmp_path):
    from evals import run
    from harness import reasons
    never = sorted(reasons.NEVER_RAN)[0]
    rows = {"pass": types.SimpleNamespace(passed=True, failure_class=""), "fail": types.SimpleNamespace(passed=False, failure_class=""),
            "cut": types.SimpleNamespace(passed=False, failure_class="token_budget_exhausted"),
            "never": types.SimpleNamespace(passed=False, failure_class=never)}
    made = []
    monkeypatch.setattr(run, "build_runner", lambda spec, gateway, outdir, modality="": made.append((spec, modality)) or types.SimpleNamespace(
        run=lambda case: rows[case.id]))
    ask = hsm.runner_ask("extract", tmp_path, "http://gw")
    assert [ask("m", types.SimpleNamespace(id=k)) for k in rows] == [1, 0, 0, None]
    assert made == [("m", "extract")]


def test_a_run_the_runner_never_graded_leaves_no_draw():
    got = hsm.draw("incumbent", [types.SimpleNamespace(id="a"), types.SimpleNamespace(id="b")], lambda s, c: None if c.id == "a" else 1)
    assert got == {"b": [1]}


def test_a_generator_source_keeps_its_stored_incumbent_draws_and_takes_the_reference_from_the_sample():
    from harness import memory_store as ms
    gen = hs.Source("gen:x_synth", hs.GEN, "extract", "generated", "", "", tuple(hs.Row(f"x{i}") for i in range(N)))
    hsm._write(hsm.SAMPLES, {"gen:x_synth": {"at": 1.0, "weaker": {f"x{i}": [0] for i in range(N)}, "weaker_spec": "ref", "rows": []}})
    conn = ms.connect()
    try:
        ev = hs.stored_sampler(conn)(gen)
    finally:
        conn.close()
    assert set(ev.weaker) == {f"x{i}" for i in range(N)} and ev.weaker_name


def test_the_night_samples_a_pending_source_stores_the_draws_and_the_screen_reads_them():
    assert hs.screen(SRC, hs.stored_sampler(None)(SRC))["state"] == hs.PENDING
    got = _night({"extract": [SRC]})
    assert got["sampled"] == ["hf:org/logs"] and got["proposed"] == ["hf:org/logs"]
    assert set(hsm.samples()["hf:org/logs"]) >= {"incumbent", "weaker", "recall", "planted", "rows"}
    assert hs.screen(SRC, hs.stored_sampler(None)(SRC))["state"] == hs.PROPOSED


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/holdout_sample.py:_write")
def test_a_fresh_sample_is_not_drawn_again_and_a_stale_one_is():
    calls, few = [], (lambda src, n=None: _raw(5))
    _night({"extract": [SRC]}, calls, few)
    assert hs.screen(SRC, hs.stored_sampler(None)(SRC))["state"] == hs.PENDING
    _night({"extract": [SRC]}, calls, few)
    assert calls == ["hf:org/logs"]
    stale = hsm.samples()
    stale["hf:org/logs"]["at"] -= (hsm.SAMPLE_FRESH_DAYS + 1) * hsm.DAY_S
    hsm._write(hsm.SAMPLES, stale)
    _night({"extract": [SRC]}, calls, few)
    assert calls == ["hf:org/logs"] * 2


def test_the_egress_budget_stops_the_night_before_any_row_is_read():
    calls = []
    got = _night({"extract": [SRC]}, calls, refuse=lambda c: "512 GiB of the day cap used")
    assert calls == [] and got["sampled"] == [] and "day cap" in got["stopped"]


def test_a_busy_machine_stops_the_night_before_any_model_runs():
    calls = []
    got = _night({"extract": [SRC]}, calls, gate=lambda c: (False, "served lanes in use"))
    assert calls == [] and got["stopped"] == "served lanes in use"


def test_a_night_draws_no_more_sources_than_its_knob_and_the_rest_wait(monkeypatch):
    monkeypatch.setattr(hsm, "SAMPLE_SOURCES", 2)
    many = [hs.Source(f"hf:org/d{i}", hs.HF, "extract", "mit", "answer") for i in range(5)]
    calls = []
    assert len(_night({"extract": many}, calls)["sampled"]) == 2
    assert len(_night({"extract": many}, calls)["sampled"]) == 2
    assert len(set(calls)) == 4


@pytest.mark.gauntlet("a-closed-table-fronting-an-open-set", site="harness/holdout_sources.py:REFERENCES")
def test_a_lane_with_no_recorded_reference_is_not_sampled_and_says_so():
    other = hs.Source("hf:org/q", hs.HF, "ocr", "mit", "answer")
    calls = []
    got = _night({"ocr": [other]}, calls)
    assert calls == [] and got["sampled"] == [] and hsm.samples() == {}
    got = hs.propose(None, gate={"closed": [{"lane": "ocr", "lacks": "x"}]}, search=lambda lane: [other], gen=lambda lane: [])
    assert "no weaker reference recorded" in hs.line("ocr", got["ocr"])


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/holdout_sample.py:sample:none-message")
def test_a_source_with_no_rows_and_a_failed_read_are_told_apart():
    empty = _night({"extract": [SRC]}, fetch=lambda src, n=None: [])
    assert empty["proposed"] == []
    said = hsm.summary(hsm.samples()["hf:org/logs"])
    assert "none of 0 rows" in said and "failed" not in said
    hsm._write(hsm.SAMPLES, {})

    def boom(src, **kw):
        raise RuntimeError("datasets-server answered 502")
    _night({"extract": [SRC]}, draw_one=boom)
    assert "sample failed" in hsm.summary(hsm.samples()["hf:org/logs"]) and "none of" not in hsm.summary(hsm.samples()["hf:org/logs"])


def test_a_failed_sample_is_recorded_and_the_source_stays_pending():
    def boom(src, **kw):
        raise RuntimeError("datasets-server answered 502")
    got = _night({"extract": [SRC]}, draw_one=boom)
    assert got["sampled"] == ["hf:org/logs"] and got["proposed"] == []
    assert "502" in hsm.summary(hsm.samples()["hf:org/logs"])
    assert hs.screen(SRC, hs.stored_sampler(None)(SRC))["state"] == hs.PENDING


def test_every_text_lane_a_source_can_grow_has_a_dated_weaker_reference():
    from harness import lanes
    text = {"extract", "pii", "code", "web", "svg"}
    assert text <= set(lanes.TEXT_SERVED) | {"pii"}
    for lane in text:
        ref = hs.reference_for(lane)
        assert ref and ref.spec and ref.why and len(ref.set_on) == 10, lane
        assert ref.spec != "mlx-community/Qwen2.5-7B-Instruct-4bit"


def test_decide_agent_claims_and_retrieval_each_record_a_reference_or_a_queued_job():
    got = {lane: hs.reference_for(lane) for lane in ("decide", "agent", "claims", "retrieval")}
    for lane, ref in got.items():
        assert ref and ref.spec and ref.why and len(ref.set_on) == 10, lane
    assert not got["agent"].job and hs.weaker_for("agent") == got["agent"].spec
    for lane in ("decide", "claims", "retrieval"):
        assert got[lane].job > 0 and hs.weaker_for(lane) == "", lane


def test_a_reference_awaiting_its_canary_is_neither_sampled_nor_used_and_the_line_names_the_job():
    other = hs.Source("hf:org/q", hs.HF, "claims", "mit", "answer")
    calls = []
    got = _night({"claims": [other]}, calls)
    assert calls == [] and got["sampled"] == [] and hsm.samples() == {}
    got = hs.propose(None, gate={"closed": [{"lane": "claims", "lacks": "x"}]}, search=lambda lane: [other], gen=lambda lane: [])
    assert f"pending canary job {hs.reference_for('claims').job}" in hs.line("claims", got["claims"])


def test_music_has_a_recorded_reason_and_video_a_generator():
    day, why = hs.NO_SOURCE["music"]
    assert len(day) == 10 and "quality" in why
    assert [s.id for s in hs.generators("video")] == ["gen:video_synth"]
    got = hs.propose(None, gate={"closed": [{"lane": "music", "lacks": "x"}]}, search=lambda lane: [], gen=lambda lane: [])
    assert "no source" in hs.line("music", got["music"])


def test_a_proposed_source_reaches_needs_you_with_its_evidence_and_a_draft_pr_button():
    _night({"extract": [SRC]})
    rows = needs_you.read_proposals()["rows"]
    assert [r["source"] for r in rows] == ["hf:org/logs"] and "passes all four screens" in rows[0]["line"]
    r = {"stops": {"proposals": {"rows": rows}}}
    (c,) = needs_you._proposals(r)
    assert c["fix"] == [{"action": "holdout_pr", "arg": "hf:org/logs"}] and "discrimination" in c["line"]
    assert owner_actions.BY_NAME["holdout_pr"].offers(r) == [("hf:org/logs", "extract: hf:org/logs")]
    assert owner_actions.BY_NAME["holdout_pr"].verb("hf:org/logs") == ["holdout-sources", "--draft-pr", "hf:org/logs"]
    assert needs_you._proposals({"stops": {}}) == []


def test_the_draft_pr_job_is_queued_once_and_only_for_a_proposed_source():
    _night({"extract": [SRC]})
    first = hsm.draft_job("hf:org/logs")
    again = hsm.draft_job("hf:org/logs")
    assert again["existed"] and again["id"] == first["id"]
    assert first["argv"][-2:] == ["--draft-run", "hf:org/logs"]
    with pytest.raises(ValueError, match="not a proposed"):
        hsm.draft_job("hf:org/other")
    assert sum(1 for j in wq.pending() if "--draft-run" in j["argv"]) == 1


def test_the_agent_opens_a_draft_in_its_own_worktree_and_cannot_merge(tmp_path):
    _night({"extract": [SRC]})
    seen = []

    def run(argv, **kw):
        seen.append((argv, kw))
        return types.SimpleNamespace(returncode=0)
    got = hsm.draft_pr("hf:org/logs", run=run, repo=tmp_path)
    assert seen[0][0][3] == "fetch" and seen[1][0][3:5] == ["worktree", "add"]
    argv, kw = seen[2]
    assert argv[:2] == ["claude", "-p"] and kw["cwd"] == got["worktree"]
    tools = argv[argv.index("--allowedTools") + 1]
    assert "merge" not in tools and "gh pr create --draft" in tools and "gh pr create:" not in tools
    assert "DRAFT" in argv[2] and "Never merge" in argv[2] and "origin/main" in " ".join(seen[1][0])


def test_the_night_command_queues_one_gpu_job_so_the_idle_rule_applies():
    from harness import cli
    for _ in range(2):
        assert cli.main(["holdout-sources", "--night"]) == 0
    jobs = [j for j in wq.pending() if j["argv"][-2:] == ["holdout-sources", "--sample"]]
    assert len(jobs) == 1 and jobs[0]["resource"] == "gpu"


def test_the_night_unit_is_scheduled_at_night():
    from harness import paths
    text = (paths.REPO / "scripts" / "launchd.sh").read_text(encoding="utf-8")
    assert 'HOLDOUT_SAMPLE_HOURS="${HOLDOUT_SAMPLE_HOURS:-2}"' in text
    assert "soh holdout-sources --night" in (paths.REPO / "scripts" / "serve-holdout-sample.sh").read_text(encoding="utf-8").replace("uv run ", "")


def test_the_proposals_file_holds_the_draft_the_agent_is_told_to_build():
    _night({"extract": [SRC]})
    (got,) = json.loads(hsm.path(hsm.PROPOSALS).read_text(encoding="utf-8"))["sources"]
    assert got["draft"]["title"] == "Grow the extract holdout from hf:org/logs" and got["lane"] == "extract"
    assert "hf:org/logs" in hsm.agent_prompt(got)
