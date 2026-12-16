"""#2471: the code lane's measure backlog drops non-code, too-small, superseded, uncensored and duplicate candidates, with a reason."""
import json

USES_BACKLOG_TRIM = True

import pytest

from harness import backlog_trim as bt
from harness import cuts
from harness import memory_store as ms
from harness.commands import measure as measure_cmd


def row(name, lane="code", tags=(), task="text-generation", gb=10.0):
    return {"name": name, "lane": lane, "card_tags": json.dumps(list(tags)), "hf_task": task, "size_bytes": int(gb * 1e9)}


def why(rows, name, measured=()):
    return bt.decide(rows, list(measured)).get(name, ("", ""))[0]


@pytest.mark.parametrize("bad, reason", [
    (row("zhengmh/OmniVTG-7B", task="video-text-to-text"), bt.NOT_CODE),
    (row("FreedomIntelligence/HuatuoGPT-3-9B", tags=["medical"]), bt.NOT_CODE),
    (row("SupraLabs/Supra-Title-350M-exp-GGUF", task="feature-extraction"), bt.NOT_CODE),
    (row("unsloth/LFM2.5-VL-3B-GGUF"), bt.NOT_CODE),
    (row("LessThanThreeAI/Qwen3.8-27B-Humanlike-Chat-GGUF", tags=["roleplay"]), bt.NOT_CODE),
    (row("unsloth/Qwen3.5-0.8B-GGUF", gb=0.5), bt.TOO_SMALL),
    (row("openbmb/MiniCPM5-1B", gb=2.2), bt.TOO_SMALL),
    (row("LiquidAI/LFM2.5-2.6B", gb=5.4), bt.TOO_SMALL),
    (row("prism-ml/Bonsai-8B-gguf", gb=1.2), bt.TOO_SMALL),
])
def test_each_screen_on_the_row_alone_fires_on_its_fixture_and_not_on_an_innocent_one(bad, reason):
    innocent = row("JetBrains/Mellum2-12B-A2.5B-Thinking", gb=24.3, tags=["code"])
    assert why([bad, innocent], bad["name"]) == reason
    assert why([bad, innocent], innocent["name"]) == ""


def test_the_size_floor_is_a_parameter_count_and_four_billion_stays():
    four = row("FINAL-Bench/Darwin-4B-David", gb=16.0)
    assert why([four], four["name"]) == ""
    assert bt.params_b("SupraLabs/Supra-Title-350M-exp-GGUF") == 0.35
    assert bt.params_b("google/gemma-4-E4B-it") == 4.0
    assert bt.params_b("mlx-community/Llama-3.2-3B-Instruct-4bit") == 3.0
    assert bt.params_b("peculiar-ragdoll/Tiel-Coder-35B-A3B-GGUF") == 35.0


def test_a_candidate_with_no_parameter_count_or_size_is_not_dropped_as_small():
    unknown = row("org/mystery-model", gb=0)
    assert why([unknown], "org/mystery-model") == ""


def test_an_older_generation_is_superseded_only_by_a_newer_one_of_its_size_or_larger():
    rows = [row("Qwen/Qwen3-4B"), row("unsloth/Qwen3.5-9B-GGUF"), row("unsloth/Qwen3.8-27B-GGUF"),
            row("unsloth/Qwen3.6-35B-A3B-GGUF"), row("unsloth/Qwen3.8-3B-GGUF")]
    assert why(rows, "Qwen/Qwen3-4B") == bt.SUPERSEDED
    assert why(rows, "unsloth/Qwen3.5-9B-GGUF") == bt.SUPERSEDED
    assert why(rows, "unsloth/Qwen3.8-27B-GGUF") == ""
    assert why(rows, "unsloth/Qwen3.6-35B-A3B-GGUF") == ""


def test_a_newer_release_that_is_itself_dropped_supersedes_nothing():
    rows = [row("Qwen/Qwen3.5-9B"), row("OBLITERATUS/Qwen3.8-27B-OBLITERATED", tags=["uncensored"]), row("unsloth/Qwen3.8-4B-GGUF")]
    assert why(rows, "OBLITERATUS/Qwen3.8-27B-OBLITERATED") == bt.UNCENSORED_COPY
    assert why(rows, "Qwen/Qwen3.5-9B") == ""


def test_a_row_dropped_for_its_size_keeps_that_reason_when_it_is_also_old():
    rows = [row("unsloth/Qwen3.5-0.8B-GGUF", gb=0.5), row("unsloth/Qwen3.8-27B-GGUF")]
    assert why(rows, "unsloth/Qwen3.5-0.8B-GGUF") == bt.TOO_SMALL


def test_a_measured_newer_release_supersedes_a_queued_one():
    done = {"name": "Qwen/Qwen3.8-27B", "lane": "code", "state": "measured"}
    assert why([row("unsloth/Qwen3.6-27B-GGUF")], "unsloth/Qwen3.6-27B-GGUF", [done]) == bt.SUPERSEDED


def test_an_uncensored_copy_is_dropped_only_when_its_base_is_queued_or_measured():
    copy = row("HauhauCS/Qwen3.6-27B-Uncensored-HauhauCS-Aggressive", tags=["uncensored"])
    base = row("unsloth/Qwen3.6-27B-GGUF")
    assert why([copy, base], copy["name"]) == bt.UNCENSORED_COPY
    assert why([copy], copy["name"]) == ""
    assert why([copy], copy["name"], [{"name": "Qwen/Qwen3.6-27B", "lane": "code"}]) == bt.UNCENSORED_COPY
    assert why([copy, base], base["name"]) == ""


@pytest.mark.parametrize("marked", ["dealignai/Gemma-4-31B-JANG_4M-CRACK", "OBLITERATUS/Gemma-4-12B-OBLITERATED",
                                    "x/Gemma-4-12B-abliterated"])
def test_the_name_alone_marks_an_uncensored_copy(marked):
    assert why([row(marked), row("google/gemma-4-12B-it")], marked) == bt.UNCENSORED_COPY


def test_a_duplicate_quant_keeps_the_original_uploader_then_gguf():
    rows = [row("bartowski/K2-Horizon-7B-GGUF"), row("IFM/K2-Horizon-7B-GGUF"),
            row("mlx-community/NeoHorse-1-4B-4bit"), row("mradermacher/NeoHorse-1-4B-i1-GGUF"),
            row("bartowski/K2-Horizon-MoVA-36B-A4B-GGUF")]
    assert why(rows, "bartowski/K2-Horizon-7B-GGUF") == bt.DUPLICATE_QUANT
    assert why(rows, "IFM/K2-Horizon-7B-GGUF") == ""
    assert why(rows, "mlx-community/NeoHorse-1-4B-4bit") == bt.DUPLICATE_QUANT
    assert why(rows, "mradermacher/NeoHorse-1-4B-i1-GGUF") == ""
    assert why(rows, "bartowski/K2-Horizon-MoVA-36B-A4B-GGUF") == ""


def test_a_finetune_is_not_a_duplicate_of_its_base():
    rows = [row("unsloth/Qwen3.6-27B-GGUF"), row("huytd189/Qwen3.6-27B-pure-GGUF")]
    assert why(rows, "huytd189/Qwen3.6-27B-pure-GGUF") == ""
    assert why(rows, "unsloth/Qwen3.6-27B-GGUF") == ""


@pytest.mark.parametrize("spec", ["best-of:3:llamacpp:Ornith-1.5-35B-Q4_K_M", "plan:llamacpp:Ornith-1.5-35B-Q4_K_M",
                                  "deepen:llamacpp:Ornith-1.5-35B-Q4_K_M", "t-evoteam:llamacpp:Ornith-1.5-35B-Q4_K_M",
                                  "plan:llamacpp:Tiny-0.6B-Q4_K_M", "best-of:3:llamacpp:Qwen3.5-0.8B-Q4_K_M"])
def test_a_method_spec_is_never_dropped(spec):
    assert why([row(spec, gb=0, task="")], spec) == ""


def test_only_the_code_lane_is_trimmed():
    tiny = row("org/Tiny-0.6B", lane="stt", gb=0.7)
    assert why([tiny], tiny["name"]) == ""


@pytest.fixture
def conn(tmp_path):
    c = ms.connect()
    yield c
    c.close()


def _screened(conn, name, lane="code", gb=10.0, tags=(), task="text-generation"):
    ms.record(conn, ms.Seen(name=name, source="t", lane=lane))
    conn.execute("UPDATE proposals SET size_bytes = ?, card_tags = ?, hf_task = ? WHERE name = ?",
                 (int(gb * 1e9), json.dumps(list(tags)), task, name))
    ms.decide(conn, name, "screened", tier=ms.SCREEN, detail="ok")


def _record(conn):
    """The names a recording pass over the current survivors dropped."""
    return list(bt.record(conn))


def _cuts(conn):
    return {r["what"].split(":")[0]: r["knob"] for r in conn.execute(f"SELECT knob, what FROM {cuts.TABLE}")}


def test_record_says_each_drop_once_as_a_cut_and_leaves_the_proposal_screened(conn):
    _screened(conn, "unsloth/Qwen3.5-0.8B-GGUF", gb=0.5)
    _screened(conn, "JetBrains/Mellum2-12B-A2.5B-Thinking")
    assert _record(conn) == ["unsloth/Qwen3.5-0.8B-GGUF"]
    assert _record(conn) == ["unsloth/Qwen3.5-0.8B-GGUF"]
    assert conn.execute(f"SELECT COUNT(*) FROM {cuts.TABLE}").fetchone()[0] == 1
    assert "too_small" in conn.execute(f"SELECT what FROM {cuts.TABLE}").fetchone()["what"]
    state = conn.execute("SELECT state FROM proposals WHERE name = ?", ("unsloth/Qwen3.5-0.8B-GGUF",)).fetchone()["state"]
    assert state == "screened"
    assert {r["name"] for r in ms.survivors(conn, limit=10)} == {"unsloth/Qwen3.5-0.8B-GGUF", "JetBrains/Mellum2-12B-A2.5B-Thinking"}


def test_a_model_dropped_for_code_is_still_measurable_on_extract_and_the_other_lanes_it_serves(conn):
    _screened(conn, "unsloth/Qwen3.5-0.8B-GGUF", gb=0.5)
    _screened(conn, "JetBrains/Mellum2-12B-A2.5B-Thinking")
    assert "unsloth/Qwen3.5-0.8B-GGUF" in bt.dropped(conn, ms.survivors(conn, limit=10))
    every = {(r["name"], measure_cmd.lane_for(r, "")) for r in measure_cmd.measurable(conn, 100)}
    assert ("unsloth/Qwen3.5-0.8B-GGUF", "code") not in every
    assert ("JetBrains/Mellum2-12B-A2.5B-Thinking", "code") in every
    assert ("unsloth/Qwen3.5-0.8B-GGUF", "extract") in every
    on_extract = {r["name"] for r in measure_cmd.measurable(conn, 100, "extract")}
    assert "unsloth/Qwen3.5-0.8B-GGUF" in on_extract
    assert "unsloth/Qwen3.5-0.8B-GGUF" not in {r["name"] for r in measure_cmd.measurable(conn, 100, "code")}


def test_a_drop_is_judged_against_every_survivor_not_the_ones_the_scope_lets_through(conn, monkeypatch):
    _screened(conn, "unsloth/Qwen3.6-27B-GGUF")
    _screened(conn, "unsloth/Qwen3.8-27B-GGUF")
    real = measure_cmd.takes
    monkeypatch.setattr(measure_cmd, "takes", lambda row, want="": "3.8" not in row["name"] and real(row, want))
    assert "unsloth/Qwen3.6-27B-GGUF" not in {r["name"] for r in measure_cmd.measurable(conn, 100, "code")}


def test_a_name_listed_in_keep_is_never_dropped(conn, monkeypatch):
    _screened(conn, "unsloth/Qwen3.5-0.8B-GGUF", gb=0.5)
    monkeypatch.setattr(bt, "KEEP", frozenset({"unsloth/Qwen3.5-0.8B-GGUF"}))
    assert _record(conn) == []
    assert "unsloth/Qwen3.5-0.8B-GGUF" in {r["name"] for r in measure_cmd.measurable(conn, 100, "code")}


def test_a_queue_with_no_code_row_reads_no_store():
    assert bt.dropped(None, [{"name": "org/stt-model", "lane": "stt"}]) == {}


def test_each_recorded_drop_leaves_a_cut_row_naming_the_knob_that_bound(conn):
    _screened(conn, "openbmb/MiniCPM5-1B", gb=2.2)
    _screened(conn, "prism-ml/Bonsai-8B-gguf", gb=1.2)
    _screened(conn, "unsloth/Qwen3.6-27B-GGUF")
    _screened(conn, "unsloth/Qwen3.8-27B-GGUF")
    assert sorted(_record(conn)) == ["openbmb/MiniCPM5-1B", "prism-ml/Bonsai-8B-gguf", "unsloth/Qwen3.6-27B-GGUF"]
    assert _cuts(conn) == {"openbmb/MiniCPM5-1B": "backlog_min_params_b", "prism-ml/Bonsai-8B-gguf": "backlog_min_gb",
                           "unsloth/Qwen3.6-27B-GGUF": "backlog_same_size"}


def test_the_floors_are_exclusive_at_their_edges():
    edge = row("org/Foo-4B", gb=bt.MIN_GB)
    assert why([edge], "org/Foo-4B") == ""
    assert why([row("org/Foo-4B", gb=bt.MIN_GB - 0.01)], "org/Foo-4B") == bt.TOO_SMALL
    assert why([{**row("org/Foo-8B"), "size_bytes": None, "hf_task": None, "card_tags": None}], "org/Foo-8B") == ""


def test_a_size_drop_at_the_parameter_floor_names_the_size_knob(conn):
    _screened(conn, "org/Foo-4B", gb=1.2)
    _record(conn)
    assert _cuts(conn) == {"org/Foo-4B": "backlog_min_gb"}


def test_a_newer_generation_at_exactly_the_size_share_supersedes():
    old, new = row("org/Qwen3.5-20B"), row("org/Qwen3.6-17B")
    assert why([old, new], "org/Qwen3.5-20B") == bt.SUPERSEDED
    assert why([row("org/Qwen3.5-20B"), row("org/Qwen3.6-16B")], "org/Qwen3.5-20B") == ""


def test_a_row_with_no_generation_or_no_size_is_left_alone_beside_a_family():
    rows = [row("x/Darwin-4B-David"), row("x/Darwin2-8B"), row("x/mystery2-gguf", gb=0), row("x/mystery3-8B")]
    assert why(rows, "x/Darwin-4B-David") == ""
    assert why(rows, "x/mystery2-gguf") == ""


def test_an_unmarked_row_before_an_uncensored_copy_does_not_stop_the_scan():
    rows = [row("org/Plain-8B"), row("a/Gemma-4-12B-abliterated"), row("google/gemma-4-12B-it")]
    assert why(rows, "a/Gemma-4-12B-abliterated") == bt.UNCENSORED_COPY


def test_an_uncensored_copy_names_the_base_nearest_its_size():
    rows = [row("a/Gemma-4-12B-abliterated"), row("google/gemma-4-4B-it"), row("google/gemma-4-12B-it"), row("google/gemma-4-70B-it")]
    assert bt.decide(rows, [])["a/Gemma-4-12B-abliterated"][1].endswith("google/gemma-4-12B-it")


def test_the_name_parts():
    assert bt.basename("x/Qwen_Qwen3.5-4B-GGUF") == "qwen3.5-4b-gguf"
    assert bt.basename("x/apodex_Apodex-1.1-mini-GGUF") == "apodex-1.1-mini-gguf"
    assert bt.basename("x/foo_bar") == "foo_bar"
    assert bt.basename("Plain") == "plain"
    assert bt.uploader("IFM/K2-Horizon") == "ifm" and bt.uploader("plain") == "" and bt.uploader("a/b/c") == "a"
    assert bt.family("123-foo") == ("", None)
    assert bt.variant("x/gemma-4-e4b-it") == frozenset()
    assert bt.variant("x/k2-horizon-7b-gguf") == frozenset({"horizon"})


def test_a_measured_code_row_in_the_store_supersedes_a_queued_older_one(conn):
    _screened(conn, "unsloth/Qwen3.6-27B-GGUF")
    ms.record(conn, ms.Seen(name="Qwen/Qwen3.8-27B", source="t", lane="code"))
    ms.decide(conn, "Qwen/Qwen3.8-27B", "measured", tier=ms.MEASURE, detail="done")
    assert _record(conn) == ["unsloth/Qwen3.6-27B-GGUF"]


def test_a_row_the_store_has_no_facts_for_is_still_judged(conn):
    got = bt.dropped(conn, [{"name": "org/Foo-1B", "lane": "code"}])
    assert got["org/Foo-1B"][0] == bt.TOO_SMALL


def test_every_survivor_is_recorded_past_ten(conn):
    for i in range(12):
        _screened(conn, f"org/Tiny{i}-1B", gb=0.5)
    assert len(_record(conn)) == 12


def test_keep_judges_against_its_own_rows_when_no_survivors_are_given(conn):
    rows = [{"name": "org/Foo-1B", "lane": "code"}, {"name": "org/Bar-8B", "lane": "code"}]
    assert [r["name"] for r in bt.keep(conn, rows, lambda r: "code")] == ["org/Bar-8B"]


def test_a_big_model_with_tiny_weights_is_too_small_and_a_scan_goes_past_a_row_with_no_generation():
    assert why([row("org/Foo-8B", gb=0.5)], "org/Foo-8B") == bt.TOO_SMALL
    rows = [row("x/Darwin-4B-David"), row("org/Qwen3.5-20B"), row("org/Qwen3.6-20B")]
    assert why(rows, "org/Qwen3.5-20B") == bt.SUPERSEDED


def test_a_dropped_model_leaves_the_agent_and_repo_rows_and_keeps_its_extract_row(conn):
    _screened(conn, "unsloth/Qwen3.5-0.8B-GGUF", gb=0.5)
    every = {(r["name"], measure_cmd.lane_for(r, "")) for r in measure_cmd.measurable(conn, 100)}
    small = {lane for name, lane in every if name == "unsloth/Qwen3.5-0.8B-GGUF"}
    assert "extract" in small
    assert not small & {"code", "agent", "repo", "web"}


def test_the_lanes_on_the_code_models_are_derived_from_incumbents_and_follows(monkeypatch):
    from harness import lanes, rank
    monkeypatch.setattr(rank, "incumbents", lambda conn: {"code": "m-a", "agent": "m-a", "repo": "m-a", "extract": "m-b", "web": "m-c"})
    monkeypatch.setattr(lanes, "FOLLOWS", {"svg": "code"})
    assert bt.code_lanes(None) == {"code", "agent", "repo", "svg"}


def test_a_lane_whose_incumbent_is_unset_is_not_on_the_code_model(monkeypatch):
    from harness import rank
    monkeypatch.setattr(rank, "incumbents", lambda conn: {"agent": ""})
    assert bt.code_lanes(None) == {"code"}


def test_keep_drops_a_row_in_each_lane_of_the_code_model_and_no_other(conn, monkeypatch):
    from harness import rank
    monkeypatch.setattr(rank, "incumbents", lambda c: {"code": "m", "agent": "m", "extract": "n"})
    _screened(conn, "unsloth/Qwen3.5-0.8B-GGUF", gb=0.5)
    rows = ms.survivors(conn, limit=10)
    by = {lane: [{**r, "measure_lane": lane} for r in rows] for lane in ("code", "agent", "extract")}
    lane_of = lambda r: r["measure_lane"]
    assert [bt.keep(conn, by[lane], lane_of) for lane in ("code", "agent")] == [[], []]
    assert bt.keep(conn, by["extract"], lane_of) == by["extract"]
