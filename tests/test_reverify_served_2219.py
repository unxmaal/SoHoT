"""A re-run a node served for this machine is this machine's baseline, so its new cases stop re-queuing it. #2219."""
import pytest

from harness import reverify, runs
from harness import workqueue as wq
from tests import job_rows
from tests.test_reverify import DAY, NOW, VERSIONS, check, conn, on, powered, queued, record_run  # noqa: F401
from tests.test_reverify_cases_1535 import _entry, _ids, _run, lane  # noqa: F401

pytestmark = pytest.mark.usefixtures("powered")


def _served(conn, results, *, at, job_id=None):
    """A run the same code lane's node served: stamped with the node's machine, naming this machine as its client."""
    client = {"hw_model": "Mac14,12", "os": "macOS-27.0.1-arm64-arm-64bit", "arch": "arm64"}
    env = {"hw_model": "Mac15,3", "os": "macOS-27.0.1-arm64-arm-64bit", "arch": "arm64", "host": "node1",
           "versions": dict(VERSIONS), "client": client}
    rows = [{"candidate": c, "case_id": case, "passed": ok, "seconds": 1.0, "failure_class": ""} for c, case, ok in results]
    rid = runs.record(conn, f"runs/served-{at}", {"receipt": {"modality": "code"}, "environment": env,
                      "specs": {c: c for c, _, _ in results}, "rows": rows}, at=at)
    if job_id is not None:
        conn.execute("UPDATE runs SET job_id = ? WHERE id = ?", (int(job_id), rid))
        conn.commit()
    return rid


def test_a_run_a_node_served_for_this_machine_is_in_its_scope_but_another_clients_is_not(conn, lane):
    record_run(conn, "code", _run("q3-4b", _ids(10)), at=NOW - DAY)
    mine = runs.here(conn)
    assert runs.served_for(conn, mine) == mine
    served = _served(conn, _run("q3-4b", _ids(10)), at=NOW - 60)
    node = runs.get(conn, served)["machine_id"]
    assert node not in mine and runs.served_for(conn, mine) == mine + [node]
    assert runs.served_for(conn, []) == []


def test_a_served_rerun_for_new_cases_counts_for_this_machine_and_does_not_queue_again(conn, lane):
    base = record_run(conn, "code", _run("q3-4b", _ids(10)), at=NOW - DAY)
    lane["all"] = set(_ids(15))
    check(conn)
    job = queued(conn)[-1]
    job_rows.put({**job, "state": wq.DONE, "rc": 0}, conn=conn)
    _served(conn, _run("q3-4b", _ids(5, 10)), job_id=job["id"], at=NOW + 60)
    got = check(conn, now=NOW + 120)
    entry = _entry(got)
    assert entry["baseline_run_id"] == base and entry["triggers"] == []
    assert len(queued(conn)) == 1
