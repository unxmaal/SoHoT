from __future__ import annotations

from harness import battery
from harness.battery import PiRun, Result


def r(task, ok, model="m", detail="", settled=True, aborted=False):
    return Result(task, model, 0, ok, detail, 1.0, PiRun(settled, aborted, 10, 5, [], ""))


def test_two_of_three_passes_a_task():
    assert battery.task_passes([r("t", True), r("t", True), r("t", False)]) is True


def test_one_of_three_fails_a_task():
    assert battery.task_passes([r("t", True), r("t", False), r("t", False)]) is False


def test_adequate_uses_the_model_bar():
    assert battery.adequate("ornith-35b", 8) is True
    assert battery.adequate("ornith-35b", 7) is False
    assert battery.adequate("qwen3-14b", 6) is True
    assert battery.adequate("qwen3-14b", 5) is False


def test_summarize_counts_per_model():
    results = [
        r("t1", True, model="a"),
        r("t1", True, model="a"),
        r("t1", False, model="a"),
        r("t2", False, model="a", detail="timeout"),
        r("t2", False, model="a", settled=False),
        r("t2", False, model="a"),
        r("t1", True, model="b"),
        r("t1", True, model="b"),
        r("t1", True, model="b"),
    ]
    rows = battery.summarize(results)
    assert [row["model"] for row in rows] == ["a", "b"]
    a = rows[0]
    assert a["tasks"] == 2
    assert a["passed"] == 1
    assert a["per_task"] == {"t1": "2/3", "t2": "0/3"}
    assert a["tokens_in"] == 60
    assert a["failures"] == {"timeout": 1, "unsettled": 1, "graded": 2}
    assert a["adequate"] is False


def test_separates_needs_both_controls():
    assert battery.separates({"cloud-opus": 0.9, "local-small": 0.1}) is True
    assert battery.separates({"cloud-opus": 0.9, "local-small": 0.5}) is False
    assert battery.separates({"cloud-opus": 0.7, "local-small": 0.1}) is False
    assert battery.separates({"cloud-opus": 0.8, "local-small": 0.3}) is True
    assert battery.separates({}) is False


def test_summarize_keeps_aborted_order_and_tokens_out():
    rows = battery.summarize([r("t", False, model="z", aborted=True), r("t", True, model="a")])
    assert [row["model"] for row in rows] == ["a", "z"]
    assert rows[1]["failures"] == {"aborted": 1}
    assert rows[0]["tokens_out"] == 5
