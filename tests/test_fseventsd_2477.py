"""A runaway fseventsd is read without root, recorded with its time, shown by `soh serving` and raised on Needs-you at RUNAWAY. #2477."""
from __future__ import annotations

import json
import sys

import pytest
from test_needs_you_2134 import NOW, gather

from harness import alert_policy, cli, fseventsd, needs_you, status_page as sp, status_words as sw

MIB, GIB, HOUR = 1024 ** 2, 1024 ** 3, 3600.0
PS = (
    "    1     2048 /sbin/launchd\n"
    "  517   150000 /System/Library/Frameworks/CoreServices.framework/Frameworks/FSEvents.framework/Versions/A/Support/fseventsd\n"
    "  900     4096 /usr/bin/fseventsd-helper\n"
)


def plant(rows):
    """Readings as the watchdog would have recorded them: (hours before NOW, bytes, pid)."""
    for ago, size, pid in rows:
        fseventsd.record({"at": NOW - ago * HOUR, "pid": pid, "rss_bytes": int(size)})


GROWTH = [(14, 12.7 * MIB, 81279), (12, 124 * MIB, 81279), (10, 791 * MIB, 81279), (8, 1.24 * GIB, 81279),
          (4, 2.23 * GIB, 81279), (2, 3.5 * GIB, 81279), (0.1, 4.7 * GIB, 81279)]


@pytest.mark.parametrize("size, level", [(12 * MIB, fseventsd.OK), (99 * MIB, fseventsd.OK), (146 * MIB, fseventsd.OK),
                                          (1 * GIB - 1, fseventsd.OK), (1 * GIB, fseventsd.WARN), (2 * GIB, fseventsd.WARN),
                                          (4 * GIB - 1, fseventsd.WARN), (4 * GIB, fseventsd.RUNAWAY), (29.5 * GIB, fseventsd.RUNAWAY)])
def test_a_reading_is_graded_ok_warn_or_runaway_and_146_mb_is_ok(size, level):
    assert fseventsd.grade(int(size)) == level


def test_the_thresholds_are_the_config_the_grade_reads(monkeypatch):
    monkeypatch.setattr(fseventsd, "WARN_BYTES", 500 * MIB)
    monkeypatch.setattr(fseventsd, "RUNAWAY_BYTES", 2 * GIB)
    assert [fseventsd.grade(x) for x in (146 * MIB, 600 * MIB, 3 * GIB)] == [fseventsd.OK, fseventsd.WARN, fseventsd.RUNAWAY]
    from harness import knobs
    assert {"fseventsd_warn", "fseventsd_runaway", "fseventsd_fresh", "fseventsd_ps"} <= set(knobs.KNOBS)


def test_ps_output_gives_the_pid_and_bytes_of_the_daemon_and_not_a_lookalike():
    assert fseventsd.parse_ps(PS) == (517, 150000 * 1024)
    assert fseventsd.parse_ps("  900 4096 /usr/bin/fseventsd-helper\n") is None and fseventsd.parse_ps("") is None


def test_readings_keep_their_times_and_show_the_growth_rate():
    plant(GROWTH)
    rows = fseventsd.readings()
    assert [r["at"] for r in rows] == sorted(r["at"] for r in rows) and len(rows) == len(GROWTH)
    assert fseventsd.rate_per_hour(rows) == pytest.approx((4.7 - 2.23) * GIB / 3.9, rel=0.01)
    assert "+" in fseventsd.line(rows, NOW) and "RUNAWAY" in fseventsd.line(rows, NOW)


def test_a_nearer_wake_records_no_second_reading_and_old_readings_are_trimmed():
    assert fseventsd.record({"at": NOW, "pid": 5, "rss_bytes": 10})
    assert not fseventsd.record({"at": NOW + fseventsd.MIN_GAP_S - 1, "pid": 5, "rss_bytes": 11})
    assert fseventsd.record({"at": NOW + fseventsd.HISTORY_S + 1, "pid": 5, "rss_bytes": 12})
    assert [r["rss_bytes"] for r in fseventsd.readings()] == [12]


def test_a_restart_gives_a_new_pid_and_the_runaway_run_and_rate_start_over():
    plant([(5, 5 * GIB, 100), (3, 6 * GIB, 100), (1, 20 * MIB, 200), (0.5, 40 * MIB, 200)])
    rows = fseventsd.readings()
    assert fseventsd.runaway_since(rows) is None
    assert fseventsd.rate_per_hour(rows) == pytest.approx(20 * MIB / 0.5, rel=0.01)


def test_needs_you_reads_nothing_at_ok_nor_warn_and_one_row_at_runaway():
    plant([(2, 12 * MIB, 7), (1, 146 * MIB, 7)])
    assert needs_you.read_fseventsd(NOW)["rows"] == []
    plant([(0.5, 2 * GIB, 7)])
    assert needs_you.read_fseventsd(NOW)["rows"] == [] and "WARN" in needs_you.read_fseventsd(NOW)["line"]
    plant([(0.2, 4.5 * GIB, 7)])
    (row,) = needs_you.read_fseventsd(NOW)["rows"]
    assert row["pid"] == 7 and row["since"] == NOW - 0.2 * HOUR and row["rate"] > 0
    (c,) = needs_you._fseventsd({"stops": {"fseventsd": {"rows": [row]}}})
    assert c["key"] == "fseventsd-runaway" and "4.5 GiB" in c["title"]
    assert alert_policy.outage("needs-you", needs_you.SERVICE + "fseventsd-runaway") == "serving memory"


def test_a_runaway_reading_older_than_the_fresh_bound_raises_nothing():
    plant([(0.4, 5 * GIB, 7)])
    assert len(needs_you.read_fseventsd(NOW)["rows"]) == 1
    assert needs_you.read_fseventsd(NOW + 0.2 * HOUR + 1)["rows"] == []


def test_the_status_page_carries_one_owner_item_with_the_evidence_then_kill_steps(tmp_path):
    plant(GROWTH)
    r = gather(tmp_path)
    assert [c["key"] for c in r["needs_you"]].count("fseventsd-runaway") == 1
    assert "RUNAWAY" in r["stops"]["fseventsd"]["line"]
    (item,) = [i for i in r["summary"]["owner"] if i["key"] == "fseventsd-runaway"]
    act = item["action"]
    assert "sudo ls -laT /System/Volumes/Data/.fseventsd" in act and "sudo sample 81279 5" in act
    assert "sudo kill -TERM 81279" in act and "launchctl kickstart -k is refused by SIP" in act
    assert act.index("sudo sample") < act.index("sudo kill -TERM")
    assert "fseventsd" in sp.page(r, NOW, token="tok")


def test_a_page_with_no_runaway_reading_has_no_item(tmp_path):
    plant([(1, 146 * MIB, 7)])
    r = gather(tmp_path)
    assert "fseventsd-runaway" not in [c["key"] for c in r["needs_you"]]


def test_the_plain_rule_tolerates_a_condition_without_its_facts():
    what, why, act = sw._fseventsd({"key": "fseventsd-runaway"})
    assert "<pid>" in act and what.endswith(".")


def test_the_tick_records_the_reading_and_says_a_warn_and_nothing_at_ok(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    reading = {"at": NOW, "pid": 9, "rss_bytes": 146 * MIB}
    monkeypatch.setattr(fseventsd, "measure", lambda now=None: reading)
    assert fseventsd.tick(NOW, act=False) == [] and fseventsd.readings() == [], "a dry run records nothing"
    assert fseventsd.tick(NOW) == [] and len(fseventsd.readings()) == 1
    reading = {"at": NOW + 600, "pid": 9, "rss_bytes": 2 * GIB}
    (line,) = fseventsd.tick(NOW + 600)
    assert "WARN" in line and "pid 9" in line and len(fseventsd.readings()) == 2


def test_a_machine_without_the_daemon_and_a_failing_ps_stop_nothing(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(fseventsd, "measure", lambda now=None: None)
    assert fseventsd.tick(NOW) == ["fseventsd: not running"]
    monkeypatch.setattr(fseventsd, "measure", lambda now=None: (_ for _ in ()).throw(OSError("no ps")))
    assert "failed" in fseventsd.tick(NOW)[0]
    monkeypatch.setattr(sys, "platform", "linux")
    assert fseventsd.tick(NOW) == []


def test_soh_serving_prints_the_recorded_reading_and_json_carries_it(tmp_path, capsys):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert cli.main(["serving", "--rows", str(empty)]) == 0
    assert "fseventsd: no reading recorded" in capsys.readouterr().out
    import time
    now = time.time()
    fseventsd.record({"at": now - 600, "pid": 9, "rss_bytes": 12 * MIB})
    fseventsd.record({"at": now, "pid": 9, "rss_bytes": int(4.2 * GIB)})
    assert cli.main(["serving", "--rows", str(empty), "--json"]) == 0
    got = capsys.readouterr()
    assert "fseventsd: RUNAWAY" in got.err + got.out
    assert json.loads(got.out)["fseventsd"]["level"] == fseventsd.RUNAWAY


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/fseventsd.py:readings:except")
def test_a_missing_record_is_empty_a_garbled_line_is_skipped_and_an_all_garbled_record_is_an_error(tmp_path):
    assert fseventsd.readings() == []
    file = tmp_path / "r.jsonl"
    file.write_text('not json\n{"at": 1.0, "pid": 3, "rss_bytes": 9}\n{"at": "x"}\n', encoding="utf-8")
    assert fseventsd.readings(file=file) == [{"at": 1.0, "pid": 3, "rss_bytes": 9}]
    file.write_text("garbled\n{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="none is a reading"):
        fseventsd.readings(file=file)
    assert fseventsd.record({"at": NOW, "pid": 3, "rss_bytes": 9}, file) and len(fseventsd.readings(file=file)) == 1


def test_an_unreadable_record_is_an_unread_section_on_the_page_and_a_line_in_soh_serving(tmp_path, capsys):
    fseventsd.path().parent.mkdir(parents=True, exist_ok=True)
    fseventsd.path().write_text("garbled\n", encoding="utf-8")
    r = gather(tmp_path)
    assert "none is a reading" in r["stops"]["fseventsd"]["error"]
    assert "fseventsd-runaway" not in [c["key"] for c in r["needs_you"]]
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert cli.main(["serving", "--rows", str(empty)]) == 0
    assert "fseventsd: the record cannot be read" in capsys.readouterr().out
