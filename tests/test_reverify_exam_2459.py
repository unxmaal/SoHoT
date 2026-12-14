"""A run of the served model on another case set is not the lane's reverify baseline. #2459."""
import pytest

from harness import reverify
from tests.test_reverify import DAY, NOW, check, conn, on, powered, record_run  # noqa: F401

pytestmark = pytest.mark.usefixtures("powered")


@pytest.fixture(autouse=True)
def exam(monkeypatch, on, powered):
    monkeypatch.setattr(reverify, "_exam_ids", lambda lane: {f"c{i}" for i in range(10)})


def _run(ids, spec="q3-4b"):
    return [(spec, i, True) for i in ids]


def _base(conn):
    got = reverify.baseline(conn, "code", _cid(conn), None)
    return got["id"] if got else None


def _cid(conn):
    return conn.execute("SELECT id FROM candidates WHERE spec = ?", ("q3-4b",)).fetchone()["id"]


def test_a_newer_run_on_another_case_set_does_not_take_the_baseline(conn):
    exam_run = record_run(conn, "code", _run(f"c{i}" for i in range(10)), at=NOW - 3 * DAY)
    record_run(conn, "code", _run(f"ops-{i}" for i in range(10)), at=NOW - DAY)
    assert _base(conn) == exam_run


def test_with_no_run_of_the_exam_there_is_no_baseline(conn):
    record_run(conn, "code", _run(f"ops-{i}" for i in range(10)), at=NOW - DAY)
    assert reverify.baseline(conn, "code", _cid(conn), None) is None


def test_a_run_sharing_some_exam_cases_is_still_a_baseline(conn):
    mixed = record_run(conn, "code", _run(["c0", "c1", "ops-1", "ops-2"]), at=NOW - DAY)
    assert _base(conn) == mixed


def test_the_check_pairs_against_the_exam_run_not_the_other_case_set(conn):
    exam_run = record_run(conn, "code", _run(f"c{i}" for i in range(10)), at=NOW - 3 * DAY)
    record_run(conn, "code", _run(f"ops-{i}" for i in range(10)), at=NOW - DAY)
    [entry] = check(conn)["planned"]
    assert entry["baseline_run_id"] == exam_run
