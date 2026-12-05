"""#2242: a cases-triggered reverify runs only the unmeasured cases, and the same unchanged gap is not re-queued past a bound."""
import json

import pytest

from harness import needs_you, reverify
from harness import workqueue as wq
from tests import job_rows
from tests.test_reverify import (DAY, NOW, VERSIONS, _latest, check, conn, on,  # noqa: F401
                                 powered, queued, record_run)
from tests.test_reverify_cases_1535 import _ids, _run, lane  # noqa: F401

pytestmark = pytest.mark.usefixtures("powered")


def _only(job):
    return json.loads(open(job["argv"][job["argv"].index("--only") + 1], encoding="utf-8").read())


@pytest.fixture
def stuck(conn, lane, monkeypatch):
    """Re-runs that pass and still leave the gap open, as when their rows were stamped for a machine that does not count them."""
    monkeypatch.setattr(reverify, "REPEAT_MAX", 2)
    old = set(_ids(10))
    monkeypatch.setattr(reverify, "_measured", lambda *a: old)
    record_run(conn, "code", _run("q3-4b", _ids(10)), at=NOW - DAY)
    lane["all"] = set(_ids(15))


def _fail(conn, at):
    """Settle the newest re-run as done with its cases run, then check again; that second check's result."""
    job = queued(conn)[-1]
    job_rows.put({**job, "state": wq.DONE, "rc": 0}, conn=conn)
    record_run(conn, "code", _run("q3-4b", _ids(5, 10)), at=at, job_id=job["id"])
    return check(conn, now=at + 60)


def test_a_cases_rerun_runs_only_the_unmeasured_cases(conn, lane):
    record_run(conn, "code", _run("q3-4b", _ids(10)), at=NOW - DAY)
    lane["all"] = set(_ids(15))
    check(conn)
    [job] = queued(conn)
    assert sorted(_only(job)) == sorted(_ids(5, 10))
    assert job["argv"][job["argv"].index("--split") + 1] == "all"


def test_another_trigger_keeps_the_whole_split(conn, lane, on):
    record_run(conn, "code", _run("q3-4b", _ids(10)), at=NOW - DAY)
    lane["all"] = set(_ids(15))
    on(versions={**VERSIONS, "mlx-lm": "0.29.1"})
    check(conn)
    [job] = queued(conn)
    assert "--only" not in job["argv"]


def test_the_only_run_settles_on_its_cases_and_is_not_the_next_baseline(conn, lane):
    base = record_run(conn, "code", _run("q3-4b", _ids(10)), at=NOW - DAY)
    lane["all"] = set(_ids(15))
    check(conn)
    job = queued(conn)[-1]
    job_rows.put({**job, "state": wq.DONE, "rc": 0}, conn=conn)
    record_run(conn, "code", _run("q3-4b", _ids(5, 10)), at=NOW + 60, job_id=job["id"])
    got = check(conn, now=NOW + 120)
    assert got["settled"][0]["outcome"] == reverify.PASSED
    [entry] = got["planned"]
    assert entry["baseline_run_id"] == base and entry["triggers"] == [] and len(queued(conn)) == 1


def test_the_same_gap_is_not_requeued_past_the_bound(conn, stuck):
    check(conn)
    for n in range(1, 4):
        [entry] = _fail(conn, NOW + n * 3600)["planned"]
    assert len(queued(conn)) == 2
    assert entry["skip"].startswith("re-queued 2 times for the same gap")


def test_a_changed_gap_starts_the_count_again(conn, stuck, lane):
    check(conn)
    _fail(conn, NOW + 3600)
    lane["all"] = set(_ids(16))
    _fail(conn, NOW + 7200)
    assert len(queued(conn)) == 3


def test_a_stopped_gap_is_a_needs_you_line_and_goes_with_the_gap(conn, stuck, lane):
    check(conn)
    _fail(conn, NOW + 3600)
    _fail(conn, NOW + 7200)
    rows = needs_you.read_reverify(conn)["rows"]
    assert [r["lane"] for r in rows] == ["code"]
    [item] = needs_you._reverify_stalled({"stops": {"reverify": {"rows": rows}}})
    assert item["key"] == "reverify-stalled-code" and "5 of 15 all cases never measured here" in item["line"]
    lane["all"] = set(_ids(10))
    assert needs_you.read_reverify(conn)["rows"] == []


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/reverify.py:_flagged_runs:jobs")
def test_only_a_run_of_an_only_job_is_flagged_not_a_whole_split_run_or_one_with_no_job(conn, lane):
    plain = record_run(conn, "code", _run("q3-4b", _ids(10)), at=NOW - DAY)
    lane["all"] = set(_ids(15))
    check(conn)
    job = queued(conn)[-1]
    job_rows.put({**job, "state": wq.DONE, "rc": 0}, conn=conn)
    only = record_run(conn, "code", _run("q3-4b", _ids(5, 10)), at=NOW + 60, job_id=job["id"])
    whole = record_run(conn, "code", _run("q3-4b", _ids(10)), at=NOW + 90)
    check(conn, now=NOW + 120)
    flagged = reverify._flagged_runs(conn)
    assert only in flagged and plain not in flagged and whole not in flagged
