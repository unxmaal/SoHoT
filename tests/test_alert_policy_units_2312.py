"""The alert policy's own functions, one assertion each for what the nightly mutation run found nothing checking. #2312."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness import alert_policy as ap
from tests.test_alert_policy_2310 import MONIT_LOG

E = 1_794_500_000.0
NINE = time.mktime((2026, 12, 3, 9, 5, 0, 0, 0, -1))
SHA = [str(i) * 40 for i in range(4)]


def _entry(at=E, kind="deploy", service="deploy", description="d"):
    return {"at": at, "kind": kind, "service": service, "description": description}


def _held(kind, service, note="", brief=False):
    return {"at": E, "kind": kind, "service": service, "note": note, "brief": brief}


def test_the_state_file_is_the_monit_directorys_alert_policy_json(tmp_path):
    assert ap.state_path(tmp_path) == tmp_path / "monit" / "alert-policy.json"


def test_a_missing_or_non_dict_state_loads_blank_and_a_saved_one_loads_back_from_the_home_given(tmp_path):
    blank = {"open": {}, "digest": [], "sent": ""}
    assert ap.load(tmp_path) == blank
    ap.state_path(tmp_path).parent.mkdir()
    ap.state_path(tmp_path).write_text("[1, 2]", encoding="utf-8")
    assert ap.load(tmp_path) == blank
    ap.state_path(tmp_path).write_text('{"open": {"s": {"since": 1.0}}}', encoding="utf-8")
    assert ap.load(tmp_path) == {"open": {"s": {"since": 1.0}}, "digest": [], "sent": ""}
    state = {"open": {"s": {"since": 1.0}}, "digest": [_held("memory", "m")], "sent": "2026-12-03"}
    ap.save(state, tmp_path)
    assert ap.load(tmp_path) == state


def test_the_state_is_read_and_written_as_utf8_whatever_the_locale(tmp_path, monkeypatch):
    seen = []
    real_read, real_write = Path.read_text, Path.write_text

    def read(self, *a, **kw):
        seen.append(("read", kw.get("encoding")))
        return real_read(self, *a, **kw)

    def write(self, *a, **kw):
        seen.append(("write", kw.get("encoding")))
        return real_write(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(Path, "write_text", write)
    ap.save({"open": {}, "digest": [], "sent": ""}, tmp_path)
    ap.load(tmp_path)
    assert seen == [("write", "utf-8"), ("read", "utf-8")]


def test_save_makes_the_missing_directories_and_writes_sorted_keys_through_a_dot_new_file(tmp_path, monkeypatch):
    home = tmp_path / "a" / "b"
    moved, real = [], ap.atomic_file.replace
    monkeypatch.setattr(ap.atomic_file, "replace", lambda src, dst: (moved.append((Path(src).name, Path(dst))), real(src, dst))[1])
    state = {"open": {"b": 1, "a": 2}, "digest": [], "sent": "x"}
    ap.save(state, home)
    path = home / "monit" / "alert-policy.json"
    assert moved == [("alert-policy.json.new", path)]
    assert path.read_text(encoding="utf-8") == json.dumps(state, sort_keys=True) != json.dumps(state)


def test_the_lock_is_the_state_files_lock_file_in_the_home_given(tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr(ap.atomic_file, "lock", lambda path: got.append(Path(path)) or "held")
    assert ap.locked(tmp_path) == "held"
    assert got == [tmp_path / "monit" / "alert-policy.json.lock"]


def test_the_clock_reads_month_day_hour_minute_in_local_time():
    assert ap._clock(NINE) == "12-03 09:05"


def test_a_held_alert_joins_the_digest_with_its_fields_and_is_not_brief_unless_said():
    state = ap._blank()
    ap._held(state, _entry(kind="memory", service="memory_pressure"), "note")
    assert state["digest"] == [{"at": E, "kind": "memory", "service": "memory_pressure", "note": "note", "brief": False}]


def test_begin_sends_a_warning_to_the_digest_with_its_text_and_holds_an_outage_under_the_hold_it_was_given():
    state = ap._blank()
    said = ap.begin(state, _entry(kind="memory", service="memory_pressure", description="mem high"))
    assert said == "digest: not an outage of SoHoT's work, so it waits for the daily digest line"
    ap.begin(state, {"at": E, "kind": "memory", "service": "memory_pressure"})
    assert [h["note"] for h in state["digest"]] == ["mem high", ""] and state["open"] == {}
    assert ap.begin(state, _entry(), hold_s=7200.0) == "held: deploys posts when it has lasted 2h"
    assert ap.begin(state, _entry(service="other")) == "held: deploys posts when it has lasted 1h"
    assert state["open"]["deploy"] == {"what": "deploys", "kind": "deploy", "since": E, "at": E, "posted": None, "reminded": None, "text": "d"}
    assert state["open"]["other"]["text"] == "d"
    ap.begin(state, {"at": E, "kind": "deploy", "service": "bare"})
    ap.begin(state, {"at": E, "kind": "deploy", "service": "bare"})
    assert state["open"]["bare"]["text"] == ""


def test_begin_on_an_open_outage_keeps_its_earliest_since_takes_the_new_time_and_keeps_its_text_when_given_none():
    state = ap._blank()
    ap.begin(state, _entry())
    ap.begin(state, {"at": E + 10, "kind": "deploy", "service": "deploy"})
    assert state["open"]["deploy"] == {"what": "deploys", "kind": "deploy", "since": E, "at": E + 10, "posted": None, "reminded": None, "text": "d"}
    ap.begin(state, _entry(at=E + 20, description="newer"), since=E - 50)
    assert state["open"]["deploy"] == {"what": "deploys", "kind": "deploy", "since": E - 50, "at": E + 20, "posted": None, "reminded": None, "text": "newer"}
    ap.begin(state, _entry(at=E + 30, description="later"), since=E + 5)
    assert state["open"]["deploy"]["since"] == E - 50


def test_an_outage_that_ended_inside_its_hold_is_a_brief_digest_line_and_one_nobody_opened_is_nothing():
    state = ap._blank()
    assert ap.end(state, "nope", E) == "" and state == ap._blank()
    ap.begin(state, _entry())
    assert ap.end(state, "deploy", E + 120) == ""
    assert state["digest"] == [{"at": E + 120, "kind": "deploy", "service": "deploy", "note": "deploys was down 2m, back before the hold", "brief": True}]
    ap.begin(state, _entry())
    state["open"]["deploy"]["posted"] = E
    assert ap.end(state, "deploy", E + 7200) == "SoHoT is working again: deploys, after 2h"


def test_how_long_an_outage_lasted_never_reads_less_than_nothing():
    assert ap._lasted({"since": 100.0}, 50.0) == "0s"


def test_a_pass_ends_every_outage_no_longer_open_and_not_one_that_began_this_instant():
    state = ap._blank()
    for entry in (_entry(), _entry(kind="queue-stale", service="queue_moves")):
        ap.begin(state, entry)
        state["open"][entry["service"]].update(posted=E, reminded=E)
    assert ap.tick(state, [], E) == [] and set(state["open"]) == {"deploy", "queue_moves"}
    assert ap.tick(state, [], E + 100) == ["SoHoT is working again: deploys, after 1m", "SoHoT is working again: queue, after 1m"]
    assert state["open"] == {}


def test_a_pass_takes_its_hold_and_its_reminder_from_what_it_was_given():
    state = ap._blank()
    alert = _entry(description="bad")
    assert ap.tick(state, [alert], E + 59, hold_s=60.0) == []
    assert ap.tick(state, [alert], E + 61, hold_s=60.0) == ["SoHoT is not working: deploys, for 1m: bad"]
    assert ap.tick(state, [alert], E + 100, hold_s=60.0, remind_s=30.0) == ["Still not working: deploys, for 1m: bad"]


def test_the_digest_line_counts_by_kind_names_a_service_and_orders_ties_by_name():
    held = [_held("memory", "m"), _held("service", "service_tts"), _held("disk", "d")]
    assert ap.digest_line(held, NINE) == ("SoHoT digest to 12-03 09:05: 3 alert(s) held back, none an outage lasting 1h: "
                                          "disk x1, memory x1, service service_tts x1")
    more = [_held("service", "service_tts"), _held("service", "service_tts"), _held("disk", "d")]
    assert ap.digest_line(more, NINE).endswith("service service_tts x2, disk x1")


def test_the_digest_line_lists_the_first_five_brief_outages_joined_and_nothing_when_there_are_none():
    held = [_held("deploy", "deploy", f"n{i}", brief=True) for i in range(1, 7)]
    assert ap.digest_line(held, NINE).endswith("deploy x6; brief outages: n1; n2; n3; n4; n5")
    assert "brief" not in ap.digest_line([_held("disk", "d", "n1")], NINE)


def test_the_digest_posts_after_its_hour_once_a_day_and_records_the_day():
    state = ap._blank()
    ap._held(state, _entry(kind="memory", service="m"), "x")
    line = ap.digest_line(list(state["digest"]), NINE)
    assert ap._digest(state, time.mktime((2026, 12, 3, 7, 59, 0, 0, 0, -1))) == []
    assert ap._digest(state, NINE) == [line]
    assert state["sent"] == "2026-12-03" and state["digest"] == []
    ap._held(state, _entry(kind="memory", service="m"), "y")
    assert ap._digest(state, NINE + 60) == []
    assert len(ap._digest(state, NINE + 86400)) == 1


def test_a_monit_exec_event_says_so_in_its_description():
    assert {e["description"] for e in ap.monit_events(MONIT_LOG)} == {"(monit exec)"}


@pytest.mark.parametrize("row", [
    {"at": E + 5, "kind": "memory", "service": "service_gateway"},
    {"at": E + 5, "kind": "service", "service": "screen"},
    {"at": E + 5, "kind": "memory", "service": "screen"},
    {"at": E + ap.SAME_EVENT_S + 1, "kind": "service", "service": "service_gateway"}])
def test_a_row_joins_a_monit_event_only_when_kind_service_and_time_all_agree(row):
    event = {"at": E, "kind": "service", "service": "service_gateway", "description": "(monit exec)"}
    assert len(ap.merged([event], [row])) == 2


def test_a_row_exactly_the_window_away_joins_and_lends_its_description_only_when_it_has_one():
    event = {"at": E, "kind": "service", "service": "service_gateway", "description": "(monit exec)"}
    row = {"at": E + ap.SAME_EVENT_S, "kind": "service", "service": "service_gateway", "description": "failed"}
    assert ap.merged([event], [row]) == [{**event, "description": "failed"}]
    assert ap.merged([event], [{k: v for k, v in row.items() if k != "description"}]) == [event]
    assert ap.merged([], [{"at": E, "kind": "memory", "service": "m", "description": "high"}]) == [
        {"at": E, "kind": "memory", "service": "m", "description": "high"}]
    assert ap.merged([], [{"at": E, "kind": "memory", "service": "m"}]) == [{"at": E, "kind": "memory", "service": "m", "description": ""}]


def _commits(*ats):
    return [{"sha": SHA[i], "at": float(at)} for i, at in enumerate(ats)]


def _at(deploy, sha, at):
    return {"id": deploy, "sha": sha, "at": float(at)}


def _shape(events):
    return [(e["at"], e["kind"], e["description"][:12] if e["kind"] == ap.NEEDS_YOU else e["description"]) for e in events]


def test_an_unserved_commit_event_names_its_sha_when_it_merged_and_the_release_still_serving():
    c = [{"sha": "ab" * 20, "at": 1_800_000_000.0}]
    assert ap.unserved_events(c, [], 0.0) == [{"at": 1_800_000_000.0, "kind": "needs-you", "service": ap.UNSERVED,
                                               "description": "abababababab merged 01-15 08:00 UTC, no release still serving"}]
    got = ap.unserved_events(c, [{"id": 7, "sha": "zz", "at": 1_800_000_000.0}], 0.0)
    assert got[0]["description"] == "abababababab merged 01-15 08:00 UTC, release 7 still serving"


def test_a_release_opens_and_closes_each_stretch_once_and_an_older_commit_or_a_repeat_closes_nothing():
    commits = _commits(100, 200)
    deploys = [_at(1, SHA[0], 150), _at(2, SHA[0], 250), _at(3, SHA[1], 300), _at(4, SHA[1], 310)]
    got = ap.unserved_events(commits, deploys, 0.0)
    assert _shape(got) == [(100.0, "needs-you", "000000000000"), (150.0, "recovered", "served"),
                           (200.0, "needs-you", "111111111111"), (300.0, "recovered", "served")]
    assert got[1] == {"at": 150.0, "kind": "recovered", "service": ap.UNSERVED, "description": "served"}
    assert got[0]["description"].endswith("01-01 00:01 UTC, no release still serving")
    assert got[2]["description"].endswith("01-01 00:03 UTC, release 1 still serving")


def test_a_commit_dated_after_the_release_that_holds_it_is_served_and_the_next_one_is_not():
    commits = _commits(100, 500, 600)
    deploys = [_at(1, SHA[1], 200), _at(2, SHA[0], 300)]
    got = ap.unserved_events(commits, deploys, 0.0)
    assert _shape(got) == [(100.0, "needs-you", "000000000000"), (200.0, "recovered", "served"), (600.0, "needs-you", "222222222222")]
    assert got[2]["description"].endswith("release 2 still serving")


def test_a_release_before_any_commit_it_holds_opens_and_closes_nothing():
    assert ap.unserved_events(_commits(100), [_at(1, SHA[0], 50)], 0.0) == []


def test_a_commit_and_a_release_at_one_instant_go_commit_first_whatever_their_positions():
    got = ap.unserved_events(_commits(100, 200), [_at(1, SHA[0], 200)], 0.0)
    assert _shape(got) == [(100.0, "needs-you", "000000000000"), (200.0, "needs-you", "111111111111")]


def test_two_releases_of_one_commit_at_one_instant_sort_without_comparing_them_and_a_release_of_no_commit_main_holds_is_ignored():
    got = ap.unserved_events(_commits(100), [_at(1, SHA[0], 300), _at(2, SHA[0], 300), _at(3, "x", 350)], 0.0)
    assert _shape(got) == [(100.0, "needs-you", "000000000000"), (300.0, "recovered", "served")]


def test_the_stretch_open_at_start_is_carried_from_its_latest_event_and_an_event_at_start_is_kept_once():
    got = ap.unserved_events(_commits(100, 200, 300, 400), [], 400.0)
    assert _shape(got) == [(400.0, "needs-you", "222222222222"), (400.0, "needs-you", "333333333333")]
    assert got[0]["description"].startswith("222222222222 merged 01-01 00:05 UTC")


def _outage(kind="deploy", service="deploy", at=E, description="a"):
    return {"at": at, "kind": kind, "service": service, "description": description}


@pytest.mark.parametrize("kind, service, what, lead", [("service", "service_gateway", "gateway", 300), ("store", "store_postgres", "store", 300),
                                                        ("deploy", "deploy", "deploys", 0)])
def test_replay_posts_an_outage_when_it_has_lasted_the_hold_counting_a_lead_only_for_a_service_or_the_store(kind, service, what, lead):
    got = ap.replay([_outage(kind, service)], E, E + 7200, step=1.0)
    assert got["posts"] == [(E + 3600 - lead, f"SoHoT is not working: {what}, for 1h: a")]


def test_replay_runs_a_pass_every_five_minutes_unless_told_otherwise():
    assert ap.replay([_outage()], E, E + 7200)["posts"] == [(E + 3600, "SoHoT is not working: deploys, for 1h: a")]


def test_replay_takes_events_from_start_through_until_and_runs_one_pass_past_until():
    inside = [_outage(), _outage("queue-stale", "queue_moves", E + 300)]
    outside = [_outage("deploy", "early", E - 1), _outage("deploy", "late", E + 3301)]
    got = ap.replay(outside[:1] + inside + outside[1:], E, E + 3300)
    assert got == {"events": 2, "posts": [(E + 3600, "SoHoT is not working: deploys, for 1h: a")],
                   "open": {"deploy": "deploys", "queue_moves": "queue"}, "still_held": {"queue_moves": "queue"}}
    assert ap.replay([_outage()], E, E)["events"] == 1


def test_replay_of_nothing_is_empty():
    assert ap.replay([], E, E + 10) == {"events": 0, "posts": [], "open": {}, "still_held": {}}


def test_replay_posts_a_recovery_at_its_own_time_and_a_recovery_of_nothing_open_is_nothing():
    rec = {"at": E + 7300, "kind": "recovered", "service": "deploy", "description": ""}
    got = ap.replay([_outage(), rec], E, E + 9000)
    assert got["posts"] == [(E + 3600, "SoHoT is not working: deploys, for 1h: a"), (E + 7300, "SoHoT is working again: deploys, after 2h 1m")]
    assert ap.replay([{**rec, "service": "nothing", "at": E}], E, E)["posts"] == []


def test_replay_keeps_a_digest_posted_on_the_pass_at_start():
    mem = {"at": NINE, "kind": "memory", "service": "memory_pressure", "description": "high"}
    got = ap.replay([mem], NINE, NINE)
    assert [p[0] for p in got["posts"]] == [NINE] and got["posts"][0][1].startswith("SoHoT digest to 12-03 09:05: 1 alert(s)")
