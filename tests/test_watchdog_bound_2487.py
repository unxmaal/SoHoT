"""One hung syscall cannot stop the watchdog: its probe and its whole run are bounded, and a stale last-completed run is a Needs-you item. #2487."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from test_needs_you_2134 import NOW, gather

from harness import alert_policy, cli, env, needs_you, status_page as sp, status_words as sw, watchdog, watchdog_beat
from tests import conftest

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def hang(monkeypatch):
    """A syscall that does not return until the test lets it: the thread it blocks is a daemon, so the test ends either way."""
    release = threading.Event()
    monkeypatch.setattr(env, "READ_PROBE_S", 0.3)
    yield release
    release.set()


def test_a_hung_listing_is_unreadable_not_a_blocked_run(hang, monkeypatch, tmp_path):
    real = os.scandir
    monkeypatch.setattr(env.os, "scandir", lambda p: hang.wait(30) or real(p))
    kind, words = env.refusal(str(tmp_path), 0, record=False)
    assert kind == env.UNREADABLE and "did not answer within" in words and str(tmp_path) in words


def test_a_hung_free_space_read_is_unreadable_too(hang, monkeypatch, tmp_path):
    monkeypatch.setattr(env, "free_gb", lambda p: hang.wait(30))
    assert env.refusal(str(tmp_path), 0, record=False)[0] == env.UNREADABLE


def test_a_listing_that_answers_in_time_is_not_refused(hang, tmp_path):
    assert env.refusal(str(tmp_path), 0, record=False) == ("", "")
    assert env.problem(str(tmp_path), 0, record=False) == ""


def test_a_listing_that_fails_fast_is_still_unreadable_with_the_old_words(monkeypatch, tmp_path):
    def denied(p):
        raise PermissionError("denied")
    monkeypatch.setattr(env.os, "scandir", denied)
    assert env.refusal(str(tmp_path), 0, record=False) == (env.UNREADABLE, f"{tmp_path} cannot be read")


def test_a_hung_probe_is_recorded_as_a_cut_of_its_knob(hang, monkeypatch, tmp_path):
    seen = []
    from harness import cuts
    monkeypatch.setattr(cuts, "cut", lambda knob, what, **kw: seen.append((knob, kw)))
    monkeypatch.setattr(env.os, "scandir", lambda p: hang.wait(30))
    env.refusal(str(tmp_path), 0)
    assert seen and seen[0][0] == "read_probe" and seen[0][1]["dropped"] == 1


RUN = """
import sys, time
from harness import watchdog_beat
watchdog_beat.WAKE_DEADLINE_S = 1.0
with watchdog_beat.deadline():
    {body}
print("finished")
"""


def child(body: str, wait: float = 30):
    return subprocess.run([sys.executable, "-c", RUN.format(body=body)], cwd=REPO, capture_output=True, text=True, timeout=wait)


def test_a_run_that_outlives_its_deadline_dumps_every_stack_and_exits():
    got = child("time.sleep(120)")
    assert got.returncode != 0 and "finished" not in got.stdout
    assert "Timeout" in got.stderr and "most recent call first" in got.stderr and "<module>" in got.stderr


def test_a_run_inside_its_deadline_finishes_and_the_timer_does_not_outlive_it():
    got = child("time.sleep(0.1)")
    assert got.returncode == 0 and "finished" in got.stdout and "Timeout" not in got.stderr


def test_a_hung_wake_inside_soh_watchdog_ends_at_the_deadline_and_leaves_the_run_unfinished(tmp_path):
    code = (
        "import time\n"
        "from harness import watchdog, watchdog_beat, cli\n"
        "import faulthandler, sys\n"
        "watchdog_beat.WAKE_DEADLINE_S = 60.0\n"
        "def hung(*a, **k):\n"
        "    faulthandler.dump_traceback_later(1.0, exit=True, file=sys.__stderr__)\n"
        "    time.sleep(60)\n"
        "watchdog.wake = hung\n"
        "raise SystemExit(cli.main(['watchdog', '--dry-run']))\n")
    env_ = {**os.environ, "LOCALHARNESS_HOME": str(tmp_path / "home"), "LH_MACHINE_HOME": str(tmp_path / "home")}
    got = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env_, capture_output=True, text=True, timeout=conftest.CHILD_RUN_S)
    assert got.returncode != 0 and "Timeout" in got.stderr
    beat = json.loads((tmp_path / "home" / "serving" / watchdog_beat.NAME).read_text(encoding="utf-8"))
    assert beat["started"] and beat.get("at") is None, "a run that began and never finished leaves no completed run"


def args(**kw):
    import argparse
    return argparse.Namespace(act=False, dry_run=True, **kw)


def test_a_completed_run_records_its_finish_and_a_failed_one_does_not(monkeypatch):
    monkeypatch.setattr(watchdog, "wake", lambda conn, **k: {})
    assert watchdog.run(args()) == 0
    done = watchdog_beat.last()
    assert done["at"] and not done.get("started")
    monkeypatch.setattr(watchdog, "wake", lambda conn, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        watchdog.run(args())
    after = watchdog_beat.last()
    assert after["at"] == done["at"] and after["started"], "the failed run began and did not finish"


def test_the_started_beat_is_on_disk_before_the_store_is_opened_so_a_deadline_in_the_connect_still_leaves_it(monkeypatch):
    from harness import memory_store as ms
    seen = []

    def connect(*a, **k):
        seen.append(watchdog_beat.last())
        raise RuntimeError("stop before wake")
    monkeypatch.setattr(ms, "connect", connect)
    with pytest.raises(RuntimeError):
        watchdog.run(args())
    assert seen[0] and seen[0]["started"], "the deadline is armed before the connect, so the beat must precede it"


def test_a_run_found_unfinished_is_still_a_cut_when_the_beat_is_written_before_the_connect(monkeypatch):
    from harness import cuts
    seen = []
    monkeypatch.setattr(cuts, "cut", lambda knob, what, **kw: seen.append(knob))
    monkeypatch.setattr(watchdog, "wake", lambda conn, **k: {})
    watchdog_beat.start(NOW)
    assert watchdog.run(args()) == 0 and seen == ["watchdog_wake_deadline"]
    seen.clear()
    assert watchdog.run(args()) == 0 and not seen


def test_the_beat_is_stale_only_after_the_limit_and_says_when_a_run_began():
    assert watchdog_beat.stale_since(NOW) is None and "no completed run" in watchdog_beat.line(NOW)
    watchdog_beat.start(NOW - 4000)
    watchdog_beat.finish(NOW - 3000)
    watchdog_beat.start(NOW - 1500)
    assert watchdog_beat.stale_since(NOW - 3000 + watchdog_beat.STALE_S - 1) is None
    assert watchdog_beat.stale_since(NOW) == NOW - 3000
    assert "began" in watchdog_beat.line(NOW) and "not finished" in watchdog_beat.line(NOW)


def test_the_status_page_raises_one_owner_item_and_the_alert_policy_files_it_under_monitoring(tmp_path):
    watchdog_beat.finish(NOW - 3000)
    r = gather(tmp_path)
    (c,) = [c for c in r["needs_you"] if c["key"] == "watchdog-stale"]
    assert "50 min" in c["why"] and c["since"] == NOW - 3000
    assert alert_policy.outage("needs-you", needs_you.SERVICE + "watchdog-stale") == "monitoring"
    assert [i["key"] for i in r["summary"]["owner"]].count("watchdog-stale") == 1
    assert "watchdog" in sp.page(r, NOW, token="tok")


def test_a_fresh_or_never_recorded_beat_raises_nothing(tmp_path):
    assert "watchdog-stale" not in [c["key"] for c in gather(tmp_path)["needs_you"]]
    watchdog_beat.finish(NOW - 60)
    assert "watchdog-stale" not in [c["key"] for c in gather(tmp_path)["needs_you"]]


def test_an_unreadable_beat_is_an_unread_section_not_a_silent_ok(tmp_path):
    p = watchdog_beat.path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("garbled", encoding="utf-8")
    assert "cannot be read" in gather(tmp_path)["stops"]["watchdog"]["error"]


def test_the_plain_rule_tolerates_a_condition_without_its_facts():
    what, why, act = sw._watchdog_stale({"key": "watchdog-stale"})
    assert what.endswith(".") and act


def test_soh_serving_prints_the_beat_and_json_carries_it(tmp_path, capsys):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert cli.main(["serving", "--rows", str(empty)]) == 0
    assert "watchdog: no completed run recorded" in capsys.readouterr().out
    watchdog_beat.finish(time.time() - 3000)
    assert cli.main(["serving", "--rows", str(empty), "--json"]) == 0
    got = capsys.readouterr()
    assert "watchdog: last completed run" in got.err + got.out and "STALE" in got.err + got.out
    assert json.loads(got.out)["watchdog"]["stale"] is True


def test_a_run_found_unfinished_by_the_next_is_a_cut_of_the_deadline_knob(monkeypatch):
    from harness import cuts
    seen = []
    monkeypatch.setattr(cuts, "cut", lambda knob, what, **kw: seen.append(knob))
    assert watchdog_beat.note_unfinished() is False
    watchdog_beat.finish(NOW)
    assert watchdog_beat.note_unfinished() is False and not seen
    watchdog_beat.start(NOW + 300)
    assert watchdog_beat.note_unfinished() is True and seen == ["watchdog_wake_deadline"]


def test_the_knobs_are_registered():
    from harness import knobs
    assert {"read_probe", "watchdog_stale", "watchdog_wake_deadline"} <= set(knobs.KNOBS)


def test_a_run_under_a_captured_stderr_without_a_file_descriptor_still_starts(monkeypatch):
    import io
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    with watchdog_beat.deadline():
        pass


def test_no_beat_and_an_unreadable_beat_are_different_answers(tmp_path):
    assert watchdog_beat.last(tmp_path / "none.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("[1]", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be read"):
        watchdog_beat.last(bad)
    bad.write_text("garbled", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be read"):
        watchdog_beat.last(bad)
