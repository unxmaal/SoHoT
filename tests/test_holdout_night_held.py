"""#2257: the holdout night sample queues nothing while the benchmarks hold is set."""
from harness import cli, hold
from harness import memory_store as ms
from harness import workqueue as wq


def test_night_queues_nothing_when_held(capsys):
    hold.hold(ms.connect(), "owner: test")
    assert cli.main(["holdout-sources", "--night"]) == 0
    assert wq.jobs() == []
    assert "benchmarks held" in capsys.readouterr().out


def test_night_queues_when_not_held():
    assert cli.main(["holdout-sources", "--night"]) == 0
    assert [j["requested_by"] for j in wq.jobs()] == ["holdout-sample"]
