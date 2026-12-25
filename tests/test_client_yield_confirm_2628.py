"""A client yield that lands as the eval stores its stop ends the confirm job paused, not failed. #2628."""
import json
import os
import signal
import types

import pytest

from evals import watch
from harness import job_procs, job_state as js, workqueue
from harness.commands import measure as measure_cmd
from tests.test_confirm_resume_1357 import CELLS, _fake_eval, _held, _in_process, _rows, conn  # noqa: F401 - fixtures

posix = pytest.mark.skipif(not hasattr(signal, "SIGUSR1"), reason="SIGUSR1 is POSIX")


def _killed_by_yield(monkeypatch, seen, rc):
    """The confirm's eval, asked to yield by a client's waiting job, dies of SIGUSR1 mid-store with `rc`, as uv reports a child a signal killed."""
    _fake_eval(monkeypatch, seen)
    real = measure_cmd._launch

    def launch(argv, **kw):
        got = real(argv, **kw)
        if not seen["calls"][-1]["ran"] or seen.get("died"):
            return got
        seen["died"] = True
        out = seen["calls"][-1]["out"]
        (out / watch.PROGRESS).write_text(json.dumps({"state": "running"}), encoding="utf-8")
        job_procs._serving_flag(os.environ[workqueue.JOB_ENV]).write_text("1", encoding="utf-8")
        return types.SimpleNamespace(returncode=rc, stderr="\npaused on request, 3 case(s) left\n")
    monkeypatch.setattr(measure_cmd, "_launch", launch)


@posix
def test_a_confirm_killed_by_the_client_yield_signal_re_pends_as_a_serving_pause_on_the_same_run(conn, tmp_path, monkeypatch):
    _held(conn, tmp_path, monkeypatch)
    job = workqueue.pending(conn)[0]
    seen = {}
    _killed_by_yield(monkeypatch, seen, 128 + signal.SIGUSR1)
    got = workqueue.run_one(job, popen=_in_process(monkeypatch))
    assert (got["state"], got["reason"]) == (js.PENDING, js.SERVING_PAUSE), got["note"]
    assert got["rc"] == watch.PAUSED
    out = seen["calls"][0]["out"]
    assert [j["id"] for j in workqueue.pending(conn)] == [job["id"]]
    again = workqueue.run_one(workqueue.get(job["id"]), popen=_in_process(monkeypatch))
    assert again["state"] == js.DONE and seen["calls"][1]["resume"] and seen["calls"][1]["out"] == out
    assert len(watch.read(out)[1]) == len(_rows(CELLS, "inc-key", "ch-key"))


@posix
def test_the_pause_request_never_kills_the_eval_once_it_has_stopped(monkeypatch):
    sig = signal.SIGUSR1
    before = signal.signal(sig, signal.SIG_DFL)
    try:
        with watch.asks_pause(watch.Watch()):
            pass
        assert signal.getsignal(sig) != signal.SIG_DFL
    finally:
        signal.signal(sig, before)
