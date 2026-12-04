"""A queue item that ends past its slot and is cut by a signal waits for its next item; a real failure says its own exit. #2273."""
import time
import types

import pytest

from evals import watch
from harness import job_procs, job_state as js, needs_you, runs
from harness import memory_store as ms
from harness import workqueue as wq
from tests.test_queue_items_1618 import EVAL, Items

SIGUSR1_RC = 158


@pytest.fixture
def stored(monkeypatch, tmp_path):
    monkeypatch.setattr(runs, "for_job", lambda c, i: {"path": str(tmp_path / "run")})
    return tmp_path / "run"


def _item_then(rc):
    """Item one ends at its slot; item two ends at its slot too, then the process exits rc."""
    calls = []

    def popen(argv, cwd=None, stdout=None, stderr=None, env=None):
        calls.append(list(argv))
        if len(calls) < 3:
            wq.item_ended(env)
        return types.SimpleNamespace(returncode=watch.PAUSED if len(calls) == 1 else rc)
    return popen, calls


def _needs(job_id):
    with wq._store() as c:
        c.row_factory = __import__("sqlite3").Row
        return [r for r in needs_you.read_jobs(c, time.time())["rows"] if r["id"] == wq.label(job_id)]


def test_an_item_cut_by_a_signal_after_its_slot_ended_waits_for_its_next_item(stored):
    job = wq.add(EVAL, title="eval")
    popen, calls = _item_then(SIGUSR1_RC)
    wq.run_one(wq.get(job["id"]), popen=popen)
    wq.run_one(wq.get(job["id"]), popen=popen)
    got = wq.get(job["id"])
    assert (got["state"], got["reason"]) == (wq.PENDING, js.NEXT_ITEM)
    assert calls[1][-3:] == ["--out", str(stored), "--resume"]
    assert _needs(job["id"]) == []


def test_a_failed_job_says_its_own_exit_not_an_earlier_items_note(stored):
    job = wq.add(EVAL, title="eval")
    wq.run_one(wq.get(job["id"]), popen=Items(2))
    assert "of a planned" in wq.get(job["id"])["note"]
    wq.run_one(wq.get(job["id"]), popen=lambda *a, **k: types.SimpleNamespace(returncode=1))
    got = wq.get(job["id"])
    assert got["state"] == wq.FAILED and "planned" not in (got["note"] or "")
    (row,) = _needs(job["id"])
    assert "planned" not in row["why"] and "1" in row["why"]


def test_a_crash_after_the_slot_flag_is_still_a_failure(stored):
    job = wq.add(EVAL, title="eval")
    popen, _ = _item_then(1)
    wq.run_one(wq.get(job["id"]), popen=popen)
    wq.run_one(wq.get(job["id"]), popen=popen)
    assert wq.get(job["id"])["state"] == wq.FAILED


@pytest.mark.parametrize("rc,flags,want", [
    (SIGUSR1_RC, {js.ITEM_FLAG}, (js.PENDING, js.NEXT_ITEM)),
    (-30, {js.ITEM_FLAG}, (js.PENDING, js.NEXT_ITEM)),
    (SIGUSR1_RC, {js.DEPLOY_FLAG}, (js.PENDING, js.DEPLOY_PAUSE)),
    (SIGUSR1_RC, set(), (js.FAILED, js.EXITED)),
    (1, {js.ITEM_FLAG}, (js.FAILED, js.EXITED)),
])
def test_a_signal_exit_follows_the_flag_that_asked_for_it(rc, flags, want):
    assert js.exit_move(rc, frozenset(flags)) == want
