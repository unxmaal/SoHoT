"""#2481: a screened candidate waiting past 14 d, and a measure row under the value floor, leave the queue as a cut and write no verdict."""
import time

import pytest

from harness import cuts, measure_gain, measure_replay, queue_value
from harness import memory_store as ms
from harness.commands import loop
from harness.commands import measure as measure_cmd

DAY = 86400.0
INC = "llamacpp:Ornith-1.5-35B-Q4_K_M"

#: Release 265's `soh measure-order --head 0` (name, expected gain per cell, GPU-minutes), in its order, as of 2026-12-18.
LIVE_265 = [
    ("ukisai/Swift-Qwen3.8-27B-GGUF", 0.0159, 1186),
    ("nvidia/NVIDIA-Nemotron-3.5-Bolt-74B-A9B-24GB-GGUF", 0.0708, 5514),
    ("conFIGur8tor/ornith15-35b-a3b-apex-mtp-fixed", 0.0114, 1287),
    ("peculiar-ragdoll/Tiel-Coder-35B-A3B-GGUF", 0.0105, 1334),
    ("unsloth/Qwen3.8-27B-GGUF", 0.0178, 3233),
    ("huytd189/Qwen3.6-27B-pure-GGUF", 0.0082, 2476),
    ("dealignai/Gemma-4-31B-JANG_4M-CRACK", 0.0174, 5829),
    ("unsloth/Qwen3.6-35B-A3B-GGUF", 0.0026, 1309),
    ("best-of:3:llamacpp:Ornith-1.5-35B-Q4_K_M", 0.0028, 1484),
    ("Jackrong/Qwopus3.6-27B-v2-MTP-GGUF", 0.0053, 2891),
    ("LessThanThreeAI/Qwen3.8-27B-Humanlike-Chat-GGUF", 0.0009, 1142),
    ("HauhauCS/Qwen3.6-35B-A3B-Uncensored-HauhauCS-Aggressive", 0.0, 1280),
    ("HauhauCS/Qwen3.6-27B-Uncensored-HauhauCS-Aggressive", 0.0053, 1098),
    ("unsloth/Qwen3.6-27B-GGUF", 0.0053, 1150),
    ("bartowski/K2-Horizon-MoVA-36B-A4B-GGUF", 0.0174, 1326),
    ("JetBrains/Mellum2-12B-A2.5B-Thinking", 0.0174, 1376),
    ("google/gemma-4-E4B-it", 0.0174, 1898),
    ("FINAL-Bench/Darwin-4B-David", 0.0174, 1920),
    ("LiquidAI/LFM2.5-24B-A2B-GGUF", 0.008, 1125),
    ("HauhauCS/Gemma4-26B-A4B-Uncensored-HauhauCS-Balanced", 0.0035, 1149),
    ("LH-Tech-AI/Shield-82M", 0.0, 57),
    ("bartowski/K2-Horizon-7B-GGUF", 0.0022, 821),
    ("bartowski/Qwen_Qwen3.5-4B-GGUF", 0.0022, 738),
    ("unsloth/gemma-4-26B-A4B-it-qat-GGUF", 0.0024, 1073),
    ("Jackrong/Qwopus3.5-27B-v3-GGUF", 0.0002, 2611),
    ("ccore/Qwen3.5-4B-3D-Coder", 0.0021, 729),
    ("HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive", 0.0021, 807),
    ("Jackrong/Qwopus3.5-9B-Coder-GGUF", 0.0021, 816),
    ("OBLITERATUS/Gemma-4-12B-OBLITERATED", 0.0021, 868),
    ("KyleHessling1/Qwopus-GLM-18B-Merged-GGUF", 0.0021, 942),
    ("openbmb/MiniCPM5-1B", 0.0022, 1079),
    ("mlx-community/granite-4.0-1b-4bit", 0.0021, 1145),
    ("mlx-community/NeoHorse-1-4B-4bit", 0.0021, 1228),
    ("Qwen/Qwen3-4B", 0.0021, 1970),
    ("Qwen/Qwen3-8B", 0.001, 2356),
    ("google/gemma-4-12B-it", 0.0021, 7019),
    ("Jackrong/Qwen3.5-9B-DeepSeek-V4-Flash-GGUF", 0.0002, 816),
    ("unsloth/Qwen3.5-9B-GGUF", 0.0002, 818),
    ("FreedomIntelligence/HuatuoGPT-3-9B", 0.0002, 2666),
    ("XiaomiMiMo/MiMo-V2.6-Distill-Qwen-9B", 0.0002, 2855),
    ("ISTA-DASLab/Qwen3.8-27B-GSQ-RCO-GGUF", 0.0, 1010),
    ("LiquidAI/LFM2.5-2.6B", 0.0, 1288),
    ("LiquidAI/LFM2.5-8B-A1B", 0.0, 1183),
    ("mlx-community/Llama-3.2-3B-Instruct-4bit", 0.0002, 1378),
    ("mlx-community/Qwen3.6-27B-OBLITERATED-MLX-4bit", 0.0001, 2496),
    ("IFM/K2-Horizon-7B-GGUF", 0.0, 2106),
    ("unsloth/LFM2.5-VL-3B-GGUF", 0.0, 698),
    ("bartowski/Qwen_Qwen3.5-0.8B-GGUF", 0.0, 665),
    ("ibm-granite/granite-4.1-8b", 0.0, 2398),
    ("unsloth/Qwen3.5-0.8B-GGUF", 0.0, 664),
    ("prism-ml/Bonsai-8B-gguf", 0.0, 683),
    ("zhengmh/OmniVTG-7B", 0.0, 2087),
    ("mradermacher/NeoHorse-1-4B-i1-GGUF", 0.0, 1777),
    ("peculiar-ragdoll/Sharp-Spark-X2.5-4B-GGUF", 0.0, 1814),
    ("SupraLabs/Supra-Title-350M-exp-GGUF", 0.0, 655),
    ("mlx-community/Qwen3-ASR-0.6B-4bit", 0.0019, 22),
    ("microsoft/VibeVoice-ASR-Streaming-7B", 0.0, 9),
]
KEEPERS = {"nvidia/NVIDIA-Nemotron-3.5-Bolt-74B-A9B-24GB-GGUF", "ukisai/Swift-Qwen3.8-27B-GGUF",
           "bartowski/K2-Horizon-MoVA-36B-A4B-GGUF", "JetBrains/Mellum2-12B-A2.5B-Thinking",
           "mlx-community/Qwen3-ASR-0.6B-4bit"}


@pytest.fixture
def conn(tmp_path):
    c = ms.connect()
    yield c
    c.close()


def _screened(conn, name, days, lane="code"):
    ms.record(conn, ms.Seen(name=name, source="t", lane=lane))
    ms.decide(conn, name, "screened", tier=ms.SCREEN, detail="ok", at=time.time() - days * DAY)


def _gain(name, expected, minutes, lane="code"):
    return measure_gain.Gain(name, lane, 0.0, 0.1, 0.1, expected, minutes)


def _live():
    rows = [{"name": n, "lane": "code"} for n, _, _ in LIVE_265]
    return rows, [_gain(n, g, m) for n, g, m in LIVE_265]


def test_a_candidate_waiting_15_days_expires_and_one_waiting_13_stays(conn):
    _screened(conn, "old/Model-27B", 15)
    _screened(conn, "young/Model-27B", 13)
    assert set(queue_value.expired(conn)) == {"old/Model-27B"}
    rows = [{"name": "old/Model-27B"}, {"name": "young/Model-27B"}, {"name": "unknown/Name"}]
    assert [r["name"] for r in queue_value.fresh(conn, rows)] == ["young/Model-27B", "unknown/Name"]


def test_the_measure_step_leaves_an_expired_candidate_out(conn):
    _screened(conn, "old/Model-27B", 15)
    _screened(conn, "young/Model-27B", 13)
    assert [r["name"] for r in measure_cmd.measurable(conn, 100, "code")] == ["young/Model-27B"]


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/queue_value.py:screened_waits:verdicts")
def test_a_wait_counts_verdicts_of_another_machine_and_of_an_unset_one(conn):
    _screened(conn, "old/Model-27B", 15)
    other = conn.execute("INSERT INTO machines (fingerprint, first_seen, last_seen) VALUES ('other-box', 1, 1)").lastrowid
    conn.execute("UPDATE verdicts SET machine_id = ?", (other,))
    assert set(queue_value.expired(conn)) == {"old/Model-27B"}
    conn.execute("UPDATE verdicts SET machine_id = NULL")
    assert set(queue_value.expired(conn)) == {"old/Model-27B"}


def test_a_method_crossing_ages_out_like_a_model(conn):
    _screened(conn, "best-of:3:" + INC, 20)
    assert list(queue_value.expired(conn)) == ["best-of:3:" + INC]


def test_a_reopened_candidate_starts_its_wait_again(conn):
    _screened(conn, "old/Model-27B", 20)
    ms.decide(conn, "old/Model-27B", "screened", tier=ms.SCREEN, detail="again", at=time.time() - 2 * DAY)
    conn.execute("UPDATE verdicts SET reopen_kind = 'retest' WHERE id = (SELECT MAX(id) FROM verdicts)")
    assert queue_value.expired(conn) == {}


def test_record_says_an_expiry_once_as_a_cut_and_writes_no_verdict(conn):
    _screened(conn, "old/Model-27B", 15)
    before = conn.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0]
    assert list(queue_value.record(conn)) == ["old/Model-27B"]
    assert list(queue_value.record(conn)) == ["old/Model-27B"]
    got = conn.execute(f"SELECT knob, what FROM {cuts.TABLE}").fetchall()
    assert [(g["knob"], "expired" in g["what"], g["what"].startswith("old/Model-27B")) for g in got] == [(queue_value.EXPIRY_KNOB, True, True)]
    assert conn.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0] == before
    assert conn.execute("SELECT state FROM proposals WHERE name = 'old/Model-27B'").fetchone()[0] == "screened"
    assert not conn.execute("SELECT 1 FROM verdicts WHERE outcome = 'declined'").fetchone()


def test_the_funnel_counts_what_waits_past_the_limit(conn):
    from harness import funnel
    _screened(conn, "old/Model-27B", 15)
    _screened(conn, "young/Model-27B", 13)
    rows = {r["name"]: r for r in funnel.proposals(conn, top=1)}
    assert (rows["old/Model-27B"]["expired"], rows["young/Model-27B"]["expired"]) == (True, False)
    assert {s["stage"]: s["expired"] for s in funnel.stages(list(rows.values()))}["screened"] == 1


def test_the_floor_replay_of_release_265_keeps_nemotron_and_drops_the_zero_gain_tail():
    rows, gains = _live()
    kept, _, dropped = queue_value.floor(rows, gains)
    names = {r["name"] for r in kept}
    assert KEEPERS <= names
    gone = {g.name: g for g in dropped}
    zero = {n for n, g, _ in LIVE_265 if g < 0.00005}
    assert zero and zero <= set(gone)
    assert not zero & names
    assert all(queue_value.key_per_h(g) < queue_value.MIN_KEY_PER_H for g in dropped)
    assert all(queue_value.key_per_h(g) >= queue_value.MIN_KEY_PER_H for g in gains if g.name in names)
    assert len(kept) + len(dropped) == len(LIVE_265)


def test_a_row_without_a_price_has_no_key_and_stays():
    kept, _, dropped = queue_value.floor([{"name": "a"}, {"name": "b"}], [_gain("a", 0.0, None), _gain("b", 0.0, 100.0)])
    assert [r["name"] for r in kept] == ["a"] and [g.name for g in dropped] == ["b"]


def test_the_floor_is_the_gain_per_gpu_hour_not_per_minute():
    just_over = queue_value.MIN_KEY_PER_H * 1.01 / 60 * 600
    just_under = queue_value.MIN_KEY_PER_H * 0.99 / 60 * 600
    kept, _, dropped = queue_value.floor([{"name": "over"}, {"name": "under"}],
                                         [_gain("over", just_over, 600.0), _gain("under", just_under, 600.0)])
    assert [r["name"] for r in kept] == ["over"] and [g.name for g in dropped] == ["under"]


def test_replay_of_the_live_queue_through_the_orders_drops_the_tail(monkeypatch):
    rows, gains = _live()
    monkeypatch.setattr(measure_gain, "order", lambda conn, r, want="", **kw: (rows, gains))
    monkeypatch.setattr(measure_replay, "survivors_at", lambda conn, at: rows)
    lines = measure_replay.today(None, head=0)
    kept = [x for x in lines if not x.startswith("dropped")]
    assert any("Nemotron-3.5-Bolt-74B" in x for x in kept)
    assert not any("OmniVTG-7B" in x for x in kept) and any(x.startswith("dropped") and "OmniVTG-7B" in x for x in lines)


@pytest.fixture
def price(monkeypatch):
    got: dict = {}
    monkeypatch.setattr(measure_gain, "minutes", lambda conn, row, lane: (got.get(row["name"]), "unpriced in the test"))
    monkeypatch.setattr(measure_gain, "incumbent_rates", lambda conn, lane: {})
    return got


def test_the_measure_step_drops_a_row_under_the_floor_before_the_ceiling_is_spent(conn, price, monkeypatch):
    rows = [{"name": "cheap/Model-27B", "lane": "code"}, {"name": "dear/Model-27B", "lane": "code"}]
    price.update({"cheap/Model-27B": 200.0, "dear/Model-27B": 2_000_000.0})
    monkeypatch.setattr(measure_cmd, "measurable", lambda store, top, want="", **kw: list(rows))
    said: list[str] = []
    got = loop.measure_queue(conn, "", 0, room=lambda row: (True, None, ""), slots=0, say=said.append)
    assert [x["name"] for x in got] == ["cheap/Model-27B"]
    assert any("below value floor" in s and "dear/Model-27B" in s for s in said)
    cut = conn.execute(f"SELECT knob, what FROM {cuts.TABLE} WHERE knob = ?", (queue_value.FLOOR_KNOB,)).fetchall()
    assert [(c["knob"], c["what"].startswith("dear/Model-27B (code)")) for c in cut] == [(queue_value.FLOOR_KNOB, True)]
    assert not conn.execute("SELECT 1 FROM verdicts WHERE outcome = 'declined'").fetchone()
