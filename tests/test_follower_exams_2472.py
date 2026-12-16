"""#2472: a code win held for its followers' missing holdouts queues them once, and is judged again when they have been sat."""
from __future__ import annotations

import json

import pytest

from harness import adopt, baseline, follower_exams, reasons
from harness import memory_store as ms
from harness import workqueue as wq
from harness.commands import adopt as adopt_cmd
from harness.commands import measure
from tests import conftest

USES_FOLLOW_CONFIG = True
STUDIO = {"fingerprint": "Mac17,15/macOS/arm64", "hw_model": "Mac17,15", "os": "macOS-27", "arch": "arm64",
          "memory_gb": 96.0, "accelerator": "unified 96GB", "runtimes": "cpu,mlx", "ceiling_gb": 66.0}
OLD, CH = "org/code-old", "org/code-challenger"
IDS = frozenset(f"x-{i:03d}" for i in range(40))


@pytest.fixture
def conn(tmp_path, monkeypatch):
    conftest.stand_in_machine(monkeypatch, STUDIO)
    monkeypatch.setattr("harness.winners.typed", lambda: {"code": OLD, "web": "org/web-old", "svg": "org/svg-old"})
    monkeypatch.setattr(baseline, "exam", lambda lane, split="all", repeat=1, suite=None: (IDS, "exam2472"))
    c = ms.connect()
    ms.remember_machine(c)
    c.commit()
    yield c
    c.close()


def _rows(key, passes):
    return [{"case_id": c, "candidate": key, "passed": i < passes, "seconds": 1.0, "peak_kb": 0, "detail": "", "output": None,
             "artifact_path": None, "warnings": [], "metrics": {}} for i, c in enumerate(sorted(IDS))]


def _sat(store_run, conn, lane, inc, ch):
    store_run(f"{lane}-holdout", lane, rows=_rows(OLD, inc) + _rows(CH, ch), specs={OLD: OLD, CH: CH}, cases_digest="exam2472", conn=conn)


def _win():
    return adopt.Verdict("code", OLD, CH, True, "beats it on code", adopt.MEASURED)


def _held(conn):
    vid = adopt.record(conn, _win(), spec=CH)
    conn.commit()
    return vid


def _jobs(conn):
    return [dict(r) for r in conn.execute("SELECT id, title, argv, state FROM jobs WHERE title LIKE 'follower holdout%' ORDER BY id")]


def test_a_code_win_held_for_both_followers_queues_exactly_two_exam_jobs_naming_the_challenger(conn):
    vid = _held(conn)
    got = adopt.queue_follower_exams(conn, vid)
    assert len(got) == 2 == len(_jobs(conn))
    assert [j["title"] for j in got] == [f"follower holdout web: {CH} over {OLD} (code verdict {vid})",
                                         f"follower holdout svg: {CH} over {OLD} (code verdict {vid})"]
    argvs = [json.loads(j["argv"]) for j in _jobs(conn)]
    assert [a[-5:] for a in argvs] == [["adopt", "--follower-exam", str(vid), "--lane", "web"], ["adopt", "--follower-exam", str(vid), "--lane", "svg"]]


def test_a_second_pass_and_a_later_verdict_for_the_same_challenger_queue_none(conn):
    vid = _held(conn)
    adopt.queue_follower_exams(conn, vid)
    assert adopt.queue_follower_exams(conn, vid) == []
    again = adopt.record(conn, adopt.Verdict("code", OLD, CH, True, "beats it on code, on a second look", adopt.MEASURED), spec=CH)
    assert adopt.queue_follower_exams(conn, again) == []
    assert len(_jobs(conn)) == 2


def test_only_the_follower_still_missing_is_queued(conn, store_run):
    _sat(store_run, conn, "web", 30, 31)
    vid = _held(conn)
    assert [j["title"].split(":")[0] for j in adopt.queue_follower_exams(conn, vid)] == ["follower holdout svg"]


def test_a_win_that_regresses_a_follower_queues_nothing(conn, store_run):
    _sat(store_run, conn, "web", 34, 12)
    vid = _held(conn)
    assert adopt.queue_follower_exams(conn, vid) == [] and _jobs(conn) == []


def test_a_loss_or_an_adopted_win_queues_nothing(conn, store_run):
    _sat(store_run, conn, "web", 30, 31)
    _sat(store_run, conn, "svg", 30, 31)
    vid = _held(conn)
    assert adopt.current(conn)["code"]["spec"] == CH
    assert adopt.queue_follower_exams(conn, vid) == [] and adopt.queue_follower_exams(conn, 999999) == []


def test_the_held_verdict_keeps_what_it_waits_for_in_its_stored_power(conn):
    vid = _held(conn)
    hold = json.loads(conn.execute("SELECT power FROM verdicts WHERE id = ?", (vid,)).fetchone()["power"])[adopt.FOLLOWER]
    assert hold == {"lanes": ["web", "svg"], "incumbent": OLD, "challenger": CH, "why": "beats it on code"}


def test_it_is_judged_again_only_when_every_follower_has_been_sat_and_adopted_if_none_regress(conn, store_run):
    vid = _held(conn)
    assert adopt.settle_follower_hold(conn, vid) is None
    _sat(store_run, conn, "web", 30, 31)
    assert adopt.settle_follower_hold(conn, vid) is None and "code" not in adopt.current(conn)
    _sat(store_run, conn, "svg", 24, 24)
    new = adopt.settle_follower_hold(conn, vid)
    assert new and new != vid and adopt.current(conn)["code"]["spec"] == CH


def test_it_is_declined_with_the_guards_reason_when_a_follower_regressed(conn, store_run):
    vid = _held(conn)
    _sat(store_run, conn, "web", 34, 12)
    _sat(store_run, conn, "svg", 24, 24)
    new = adopt.settle_follower_hold(conn, vid)
    got = conn.execute("SELECT outcome, detail, failure_class FROM verdicts WHERE id = ?", (new,)).fetchone()
    assert "code" not in adopt.current(conn) and "web lane follows it" in got["detail"] and "significantly worse" in got["detail"]
    assert got["failure_class"] == reasons.INCONCLUSIVE


def test_a_settled_verdict_is_not_judged_a_second_time(conn, store_run):
    vid = _held(conn)
    _sat(store_run, conn, "web", 30, 31)
    _sat(store_run, conn, "svg", 24, 24)
    new = adopt.settle_follower_hold(conn, vid)
    assert adopt.settle_follower_hold(conn, vid) is None
    assert conn.execute("SELECT COUNT(*) FROM verdicts WHERE id > ?", (new,)).fetchone()[0] == 0


def test_a_by_hand_win_on_code_is_adopted_but_says_loudly_the_follower_check_was_skipped(conn, capsys):
    hand = adopt.Verdict("code", OLD, CH, True, "owner's choice", adopt.BY_HAND, forced=True)
    vid = adopt.record(conn, hand, spec=CH)
    assert adopt.current(conn)["code"]["spec"] == CH
    assert "WITHOUT the follower check" in capsys.readouterr().err
    assert "WITHOUT the follower check" in conn.execute("SELECT detail FROM verdicts WHERE id = ?", (vid,)).fetchone()["detail"]


def test_a_by_hand_win_the_followers_would_not_hold_and_a_loss_say_nothing(conn, store_run, capsys):
    _sat(store_run, conn, "web", 30, 31)
    _sat(store_run, conn, "svg", 30, 31)
    for v in (adopt.Verdict("code", OLD, CH, True, "hand", adopt.BY_HAND), adopt.Verdict("code", OLD, CH, False, "lost", adopt.BY_HAND),
              adopt.Verdict("image", OLD, CH, True, "hand", adopt.BY_HAND)):
        assert adopt._by_hand_notice(conn, v, CH) is v
    assert capsys.readouterr().err == ""


def test_the_queue_accepts_the_job_and_the_adopt_screen_does_not_mistake_it_for_a_challenger(conn):
    vid = _held(conn)
    argv = adopt.follower_job_argv(vid, "web")
    assert adopt_cmd.argv_screen_refusal(argv) == ""
    assert wq.titled_jobs(conn, "follower holdout web:", (wq.PENDING,)) == []
    adopt.queue_follower_exams(conn, vid)
    assert [j["state"] for j in wq.titled_jobs(conn, f"follower holdout web: {CH} over {OLD} (", (wq.PENDING,))] == [wq.PENDING]
    assert wq.titled_jobs(conn, f"follower holdout web: {CH}x", (wq.PENDING,)) == []


def test_the_job_runs_the_followers_holdout_for_the_pair_then_judges_the_win_again(conn, store_run, monkeypatch):
    vid = _held(conn)
    _sat(store_run, conn, "svg", 24, 24)
    ran = []

    def launch(argv, *a, **k):
        ran.append(argv)
        _sat(store_run, ms.connect(), "web", 30, 31)
        return measure.Launched(0, "", False, 0.1)

    monkeypatch.setattr(measure, "_launch", launch)
    assert follower_exams.run(vid, "web") == 0
    assert len(ran) == 1 and ["--modality", "web", "--split", "holdout", "--candidates", f"{OLD},{CH}"] == ran[0][ran[0].index("--modality"):][:6]
    assert ms.connect().execute("SELECT 1 FROM adoptions WHERE lane = 'code'").fetchone()


def test_the_job_does_nothing_for_a_verdict_that_is_not_held_for_that_lane(conn, monkeypatch):
    monkeypatch.setattr(measure, "_launch", lambda *a, **k: pytest.fail("ran an exam"))
    assert follower_exams.run(424242, "web") == 0


@pytest.mark.gauntlet("two-durable-writes-with-no-repair-for-the-gap", site="harness/adopt.py:settle_follower_hold")
def test_a_crash_between_judging_the_win_again_and_marking_it_settled_is_repaired_by_a_rerun(conn, store_run, monkeypatch):
    vid = _held(conn)
    _sat(store_run, conn, "web", 30, 31)
    _sat(store_run, conn, "svg", 24, 24)
    real = adopt._mark_settled
    monkeypatch.setattr(adopt, "_mark_settled", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("died between the writes")))
    with pytest.raises(RuntimeError):
        adopt.settle_follower_hold(conn, vid)
    judged = conn.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0]
    adoptions = conn.execute("SELECT COUNT(*) FROM adoptions WHERE lane = 'code'").fetchone()[0]
    assert adoptions == 1 and adopt._held_for(conn, vid) is not None
    monkeypatch.setattr(adopt, "_mark_settled", real)
    monkeypatch.setattr(adopt, "record", lambda *a, **k: pytest.fail("judged the win a second time"))
    new = adopt.settle_follower_hold(conn, vid)
    assert new and adopt._held_for(conn, vid) is None
    assert conn.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0] == judged
    assert conn.execute("SELECT COUNT(*) FROM adoptions WHERE lane = 'code'").fetchone()[0] == adoptions
    assert adopt.settle_follower_hold(conn, vid) is None


def test_each_job_is_the_exact_command_titled_for_the_challenger_run_from_the_repo_by_adopt(conn, monkeypatch):
    import sys

    from harness import paths
    vid = _held(conn)
    seen = []
    real = wq.add
    monkeypatch.setattr(wq, "add", lambda argv, **kw: seen.append((argv, kw)) or real(argv, **kw))
    adopt.queue_follower_exams(conn, vid)
    assert [a for a, _ in seen] == [[sys.executable, "-m", "harness.cli", "adopt", "--follower-exam", str(vid), "--lane", lane]
                                    for lane in ("web", "svg")]
    assert adopt.follower_job_argv(vid, "web") == seen[0][0]
    for (_, kw), lane in zip(seen, ("web", "svg")):
        assert kw == {"title": f"follower holdout {lane}: {CH} over {OLD} (code verdict {vid})", "cwd": str(paths.REPO),
                      "requested_by": "adopt", "conn": conn}
    row = conn.execute("SELECT priority, requested_by, cwd FROM jobs WHERE title LIKE 'follower holdout web%'").fetchone()
    assert (row["priority"], row["requested_by"], row["cwd"]) == (0, "adopt", str(paths.REPO))


def test_a_lane_already_queued_is_skipped_and_the_next_one_still_queued(conn):
    vid = _held(conn)
    adopt.queue_follower_exams(conn, vid)
    conn.execute("DELETE FROM jobs WHERE title LIKE 'follower holdout svg%'")
    conn.commit()
    assert [j["title"].split(":")[0] for j in adopt.queue_follower_exams(conn, vid)] == ["follower holdout svg"]
    assert len(_jobs(conn)) == 2


def test_a_challenger_whose_name_holds_the_title_words_is_still_found_by_its_own_prefix(conn):
    odd = "org/odd (code verdict model"
    win = adopt.Verdict("code", OLD, odd, True, "won", adopt.MEASURED)
    vid = adopt.record(conn, win, spec=odd)
    assert len(adopt.queue_follower_exams(conn, vid)) == 2 and adopt.queue_follower_exams(conn, vid) == []
    assert adopt.follower_job_title("web", OLD, odd, vid).startswith(adopt.follower_job_prefix("web", OLD, odd))


def test_the_win_is_judged_again_as_the_same_measured_win_on_the_spec_that_ran_and_the_mark_keeps_the_hold(conn, store_run, monkeypatch):
    vid = _held(conn)
    _sat(store_run, conn, "web", 30, 31)
    _sat(store_run, conn, "svg", 24, 24)
    seen = []
    real = adopt.record
    monkeypatch.setattr(adopt, "record", lambda c, v, **kw: seen.append((v, kw)) or real(c, v, **kw))
    new = adopt.settle_follower_hold(conn, vid)
    assert seen == [(adopt.Verdict("code", OLD, CH, True, "beats it on code", adopt.MEASURED, evidence={"settles": vid}), {"spec": CH})]
    assert conn.execute("SELECT detail FROM verdicts WHERE id = ?", (new,)).fetchone()["detail"] == "code: beats it on code"
    marked = json.loads(conn.execute("SELECT power FROM verdicts WHERE id = ?", (vid,)).fetchone()["power"])[adopt.FOLLOWER]
    assert marked == {"lanes": ["web", "svg"], "incumbent": OLD, "challenger": CH, "why": "beats it on code", "settled": new}
    assert json.loads(conn.execute("SELECT power FROM verdicts WHERE id = ?", (new,)).fetchone()["power"])["settles"] == vid
    assert adopt._settler(conn, vid) == new and adopt._settler(conn, new) is None


def test_a_hold_with_no_why_is_judged_again_with_an_empty_one(conn, store_run):
    vid = _held(conn)
    power = json.loads(conn.execute("SELECT power FROM verdicts WHERE id = ?", (vid,)).fetchone()["power"])
    del power[adopt.FOLLOWER]["why"]
    conn.execute("UPDATE verdicts SET power = ? WHERE id = ?", (json.dumps(power), vid))
    conn.commit()
    _sat(store_run, conn, "web", 30, 31)
    _sat(store_run, conn, "svg", 24, 24)
    new = adopt.settle_follower_hold(conn, vid)
    assert conn.execute("SELECT detail FROM verdicts WHERE id = ?", (new,)).fetchone()["detail"] == "code: "


def test_a_by_hand_win_is_judged_on_the_spec_that_ran_not_on_the_verdicts_own_name(conn, store_run, capsys):
    _sat(store_run, conn, "web", 30, 31)
    _sat(store_run, conn, "svg", 30, 31)
    hand = adopt.Verdict("code", OLD, "an-alias", True, "hand", adopt.BY_HAND, forced=True)
    assert adopt._by_hand_notice(conn, hand, CH) is hand
    adopt.record(conn, hand, spec=CH)
    assert capsys.readouterr().err == ""


def test_the_by_hand_notice_flushes_stderr_and_joins_each_followers_reason_with_a_semicolon(conn, monkeypatch):
    import builtins
    import sys
    seen = []
    monkeypatch.setattr(builtins, "print", lambda *a, **k: seen.append((a, k)))
    hand = adopt.Verdict("code", OLD, CH, True, "owner's choice", adopt.BY_HAND, forced=True)
    got = adopt._by_hand_notice(conn, hand, CH)
    web, svg = (adopt.follower_regression(conn, f, OLD, CH) for f in ("web", "svg"))
    assert got.why == f"adopted by hand WITHOUT the follower check: {web}; {svg} (owner's choice)"
    assert seen == [((f"  code: {got.why}",), {"file": sys.stderr, "flush": True})]


def test_the_by_hand_notice_leaves_a_lost_by_hand_verdict_and_a_measured_win_alone_even_when_followers_would_hold(conn, capsys):
    for v in (adopt.Verdict("code", OLD, CH, False, "lost", adopt.BY_HAND), adopt.Verdict("code", OLD, CH, True, "won", adopt.MEASURED),
              adopt.Verdict("code", OLD, CH, False, "lost", adopt.MEASURED)):
        assert adopt._by_hand_notice(conn, v, CH) is v
    assert capsys.readouterr().err == ""


def test_the_hold_names_the_spec_that_ran_and_falls_back_to_the_verdicts_challenger(conn):
    win = adopt.Verdict("code", OLD, "an-alias", True, "won", adopt.MEASURED)
    assert adopt._follower_guard(conn, win, CH).evidence[adopt.FOLLOWER]["challenger"] == CH
    assert adopt._follower_guard(conn, win, "").evidence[adopt.FOLLOWER]["challenger"] == "an-alias"


def test_a_verdict_with_an_empty_stored_power_is_held_for_nothing(conn):
    vid = _held(conn)
    conn.execute("UPDATE verdicts SET power = '' WHERE id = ?", (vid,))
    conn.commit()
    assert adopt._held_for(conn, vid) is None and adopt.queue_follower_exams(conn, vid) == []
