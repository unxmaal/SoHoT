"""The lane scope must not be a sample of the backlog. Issue #209.

`--lane` was applied AFTER `ms.judgeable(limit=top * 4)`, so a narrow budget
narrowed the population the filter could see. At --top 25 the sample is 100 of
114 and nothing shows; at --top 2 it is 8, and the image lane reported empty
while holding five candidates. A narrow budget is when the scope matters most.
"""
import argparse

from harness import cli


class _Store:
    """Records the limit it was asked for, so the order can be asserted."""

    def __init__(self, rows):
        self.rows = rows

    def close(self):
        pass


def _rows():
    """Twenty rows, with the only image row LAST, which is the case that bit."""
    out = [{"name": f"org/code{i}", "lane": "code", "description": "",
            "times": 1} for i in range(19)]
    out.append({"name": "org/theimage", "lane": "image", "description": "",
                "times": 1})
    return out


def test_the_lane_scope_sees_the_whole_backlog(monkeypatch):
    asked = []

    def judgeable(conn, limit=50, limit_knob=""):
        asked.append(limit)
        return _rows()

    monkeypatch.setattr("harness.memory_store.judgeable", judgeable)
    rows, waiting = cli._queueable(_Store(_rows()), "image")
    assert [r["name"] for r in rows] == ["org/theimage"]
    assert waiting == 1
    assert asked and min(asked) > len(_rows()), (
        "the fetch must not be sized from --top, or the filter samples")


def test_an_unscoped_queue_keeps_every_row(monkeypatch):
    monkeypatch.setattr("harness.memory_store.judgeable",
                        lambda conn, limit=50, limit_knob="": _rows())
    rows, waiting = cli._queueable(_Store(_rows()), "")
    assert waiting == 20


def test_a_text_candidate_is_in_scope_for_the_web_lane(monkeypatch):
    """The scope asks lanes.serves, not equality, so #208's fix survives."""
    monkeypatch.setattr("harness.memory_store.judgeable",
                        lambda conn, limit=50, limit_knob="": _rows())
    rows, waiting = cli._queueable(_Store(_rows()), "web")
    assert waiting == 19


def test_the_denominator_counts_only_what_a_screen_could_answer(monkeypatch, capsys):
    """rank() drops adapters and laneless rows, so counting before it says
    "2 of 11 waiting" for a lane holding 6 LoRAs and 5 models."""
    rows = [{"name": "org/real", "lane": "image", "description": "", "times": 1},
            {"name": "org/a-style-lora", "lane": "image", "description": "",
             "times": 1},
            {"name": "org/b-style-LoRA", "lane": "image", "description": "",
             "times": 1}]
    monkeypatch.setattr("harness.memory_store.judgeable",
                        lambda conn, limit=50, limit_knob="", scored=False: rows)
    monkeypatch.setattr("harness.memory_store.connect", lambda *a, **k: _Store(rows))
    monkeypatch.setattr("harness.memory_store.retest_counts", lambda conn: {
        "due": 0, "pending": 0, "final": 0, "recovered": 0})
    monkeypatch.setattr("harness.rank.serving", lambda *a, **k: set())
    monkeypatch.setattr("harness.rank.incumbents", lambda conn: {})
    monkeypatch.setattr("harness.rank.lanes_with_receipts", lambda *a, **k: set())
    cli._report_queue(argparse.Namespace(lane="image", top=25, json=False))
    out = capsys.readouterr().out
    assert "1 of 1 waiting" in out, out


def test_the_screen_tier_scopes_before_limiting_too(monkeypatch, capsys):
    """The loop fetched two image models and then reported "nothing queued to
    screen", because _report_screen sampled `top * 4` rows and filtered those.
    The tier that runs the model had the defect the report tier had."""
    rows = [{"name": f"org/code{i}", "lane": "code", "description": "",
             "times": 1, "registry": "huggingface"} for i in range(19)]
    rows.append({"name": "org/theimage", "lane": "image", "description": "",
                 "times": 1, "registry": "huggingface"})
    monkeypatch.setattr("harness.memory_store.judgeable",
                        lambda conn, limit=50, limit_knob="", scored=False: rows)
    monkeypatch.setattr("harness.memory_store.connect",
                        lambda *a, **k: _Store(rows))
    monkeypatch.setattr("harness.fetching.missing",
                        lambda name, conn=None: [name])
    monkeypatch.setattr("harness.rank.serving", lambda *a, **k: set())
    monkeypatch.setattr("harness.rank.incumbents", lambda conn: {})
    monkeypatch.setattr("harness.rank.lanes_with_receipts", lambda *a, **k: set())
    monkeypatch.setattr("harness.lane_gate.shut", lambda *a, **k: {})
    monkeypatch.setattr("harness.prefilter.split", lambda conn, rows, **k: (rows, {}))
    cli._report_screen(argparse.Namespace(lane="image", top=2, run=False,
                                          json=False))
    out = capsys.readouterr().out
    assert "nothing queued to screen" not in out, out
    assert "org/theimage" in out, out


def test_a_fetched_candidate_below_the_rank_head_is_still_screened(monkeypatch, capsys):
    """#376: the loop fetched six models and screened none of them, because the
    top N of the plan were rows the fetch had skipped for budget."""
    rows = [{"name": "org/x", "lane": "image", "description": "", "times": 1,
             "registry": "huggingface"}]
    waiting = [{"name": f"org/big{i}", "state": "waiting-on-fetch",
                "why_not": "weights are not on disk"} for i in range(3)]
    fetched = {"name": "org/fetched", "state": "ready", "why_not": "",
               "modality": "image", "candidate": "x"}
    monkeypatch.setattr("harness.memory_store.judgeable",
                        lambda conn, limit=50, limit_knob="", scored=False: rows)
    monkeypatch.setattr("harness.memory_store.connect",
                        lambda *a, **k: _Store(rows))
    monkeypatch.setattr("harness.rank.serving", lambda *a, **k: set())
    monkeypatch.setattr("harness.rank.incumbents", lambda conn: {})
    monkeypatch.setattr("harness.rank.lanes_with_receipts", lambda *a, **k: set())
    monkeypatch.setattr("harness.screen.plan", lambda ranked, **k: waiting + [fetched])
    monkeypatch.setattr("harness.screen.argv", lambda r, **k: ["screen", r["name"]])
    monkeypatch.setattr("harness.lane_gate.shut", lambda *a, **k: {})
    monkeypatch.setattr("harness.prefilter.split", lambda conn, rows, **k: (rows, {}))
    cli._report_screen(argparse.Namespace(lane="", top=2, run=False, json=False))
    out = capsys.readouterr().out
    assert "1 ready to screen" in out and "org/fetched" in out, out


def test_a_survivor_in_the_scoped_lane_below_the_cut_is_measured(tmp_path):
    """#386: the loop took the newest N survivors, then kept the scoped lane."""
    from harness import memory_store as ms
    store = ms.connect()
    try:
        for name, lane in [("org/theimage", "image")] + [
                (f"org/code{i}", "code") for i in range(4)]:
            ms.record(store, ms.Seen(name=name, source="t", kind="weights",
                                     lane=lane, why="seeded"))
            ms.decide(store, name, "screened", tier=ms.SCREEN,
                      detail="1 case(s) passed a screen")
        assert [r["name"] for r in cli.measurable(store, 2, "image")] == ["org/theimage"]
        assert len(cli.measurable(store, 2, "")) == 2
    finally:
        store.close()
