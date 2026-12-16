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


def test_record_writes_each_drop_as_a_declined_verdict_with_its_reason_and_keeps_the_rest(conn):
    _screened(conn, "unsloth/Qwen3.5-0.8B-GGUF", gb=0.5)
    _screened(conn, "JetBrains/Mellum2-12B-A2.5B-Thinking")
    gone = _record(conn)
    assert gone == ["unsloth/Qwen3.5-0.8B-GGUF"]
    held = conn.execute("SELECT p.state, v.outcome, v.reason, v.judge, v.detail FROM proposals p JOIN verdicts v "
                        "ON v.id = p.state_verdict_id WHERE p.name = ?", ("unsloth/Qwen3.5-0.8B-GGUF",)).fetchone()
    assert (held["state"], held["outcome"], held["judge"]) == ("declined", "declined", bt.JUDGE)
    assert "too_small" in held["detail"]
    assert [r["name"] for r in ms.survivors(conn, limit=10)] == ["JetBrains/Mellum2-12B-A2.5B-Thinking"]


def test_the_queue_leaves_a_drop_out_before_it_is_recorded(conn):
    _screened(conn, "unsloth/Qwen3.5-0.8B-GGUF", gb=0.5)
    _screened(conn, "JetBrains/Mellum2-12B-A2.5B-Thinking")
    got = {r["name"] for r in measure_cmd.measurable(conn, 100)}
    assert got == {"JetBrains/Mellum2-12B-A2.5B-Thinking"}
    assert len(ms.survivors(conn, limit=10)) == 2


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/backlog_trim.py:overridden:verdicts")
def test_a_hand_reopen_of_a_drop_stands_and_is_not_dropped_again(conn):
    _screened(conn, "unsloth/Qwen3.5-0.8B-GGUF", gb=0.5)
    _record(conn)
    ms.retract(conn, "unsloth/Qwen3.5-0.8B-GGUF", "owner: measure it anyway", outcome="screened", tier=ms.SCREEN)
    assert _record(conn) == []
    assert {r["name"] for r in measure_cmd.measurable(conn, 100)} == {"unsloth/Qwen3.5-0.8B-GGUF"}


def test_each_recorded_drop_leaves_a_cut_row_naming_the_knob_that_bound(conn):
    _screened(conn, "openbmb/MiniCPM5-1B", gb=2.2)
    _screened(conn, "prism-ml/Bonsai-8B-gguf", gb=1.2)
    _screened(conn, "unsloth/Qwen3.6-27B-GGUF")
    _screened(conn, "unsloth/Qwen3.8-27B-GGUF")
    assert sorted(_record(conn)) == ["openbmb/MiniCPM5-1B", "prism-ml/Bonsai-8B-gguf", "unsloth/Qwen3.6-27B-GGUF"]
    got = {r["what"].split(":")[0]: r["knob"] for r in conn.execute(f"SELECT knob, what FROM {cuts.TABLE}")}
    assert got == {"openbmb/MiniCPM5-1B": "backlog_min_params_b", "prism-ml/Bonsai-8B-gguf": "backlog_min_gb",
                   "unsloth/Qwen3.6-27B-GGUF": "backlog_same_size"}


def test_a_queue_with_no_code_row_reads_no_store():
    assert bt.dropped(None, [{"name": "org/stt-model", "lane": "stt"}]) == {}
