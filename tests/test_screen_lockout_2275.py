"""#2275: a loader missing a file our snapshot lacks is the repo's layout or a refetch, and a screen lockout reopens itself."""
import argparse
import subprocess

import pytest

from harness.commands import measure as measure_cmd
from harness.commands import screen as screen_cmd
from harness import cli, downloads, memory, monitor, reasons, screen
from harness import memory_store as ms

NAME = "kishida/Q3-8B-KVA-Projector"
OTHER = "org/fine-model"
CONFIG = "/hf/hub/models--kishida--Q3-8B-KVA-Projector/snapshots/e5a2f56f/config.json"
WARM = ("chunk-bytes: warm-up: gateway returned HTTP 404: {\"error\": \"[Errno 2] No such file or directory: '"
        + CONFIG + "'\"}")


class _Done:
    returncode = 0
    stderr = ""


def _listing(*files):
    return lambda repo: [{"rfilename": f} for f in files]


def _verdict(text=WARM):
    return screen.decide_class(reasons.HARNESS_ERROR, text)


@pytest.fixture
def store():
    conn = ms.connect()
    for n in (NAME, OTHER):
        ms.record(conn, ms.Seen(name=n, source="t", kind="weights", lane="llm", why="seeded"))
    yield conn
    conn.close()


def test_the_missing_file_is_read_from_the_loaders_error():
    assert reasons.snapshot_miss(WARM) == ("kishida/Q3-8B-KVA-Projector", "config.json")
    assert reasons.snapshot_miss("No such file or directory: '/x/run.py'") is None
    assert reasons.snapshot_miss("") is None and reasons.snapshot_miss(None) is None
    assert reasons.snapshot_miss("NO SUCH FILE OR DIRECTORY: '/h/models--a--b/snapshots/c/d/e.json'") == ("a/b", "d/e.json")


def test_a_file_the_repo_does_not_ship_is_its_layout_not_a_harness_error(store):
    got = screen_cmd.missing_in_snapshot(store, NAME, NAME, _verdict(), _listing("README.md", "p.safetensors"))
    assert (got.outcome, got.failure_class) == ("declined", reasons.LOAD_FAILED_LAYOUT)
    assert "ships no config.json" in got.detail and got.until.startswith(("runner:", "format:", "version:"))


def test_a_file_the_repo_ships_is_refetched(store):
    got = screen_cmd.missing_in_snapshot(store, NAME, NAME, _verdict(), _listing("config.json"))
    assert (got.outcome, got.failure_class) == ("queued", reasons.INCOMPLETE_COPY)
    assert got.failure_class in reasons.REFETCH


def test_an_unread_listing_leaves_the_harness_error(store):
    def down(repo):
        raise OSError("no network")
    assert screen_cmd.missing_in_snapshot(store, NAME, NAME, _verdict(), down).failure_class == reasons.HARNESS_ERROR
    assert screen_cmd.missing_in_snapshot(store, NAME, NAME, _verdict(), _listing()).failure_class == reasons.HARNESS_ERROR


def test_another_failure_is_not_read_as_a_missing_file(store):
    v = screen.decide_class(reasons.SERVER_DEAD)
    assert screen_cmd.missing_in_snapshot(store, NAME, NAME, v, _listing("x")) is v


def _lock(store):
    for i in range(2):
        ms.decide(store, NAME, "queued", tier=ms.SCREEN, detail=f"harness {i}", reason=reasons.HARNESS,
                  failure_class=reasons.HARNESS_ERROR)
    v = screen_cmd.harness_stuck(store, NAME, _verdict())
    ms.decide(store, NAME, v.outcome, tier=ms.SCREEN, detail=v.detail, reason=v.reason, until=v.until,
              failure_class=v.failure_class)


def _state(store, name=NAME):
    return store.execute("SELECT state FROM proposals WHERE name = ?", (name,)).fetchone()["state"]


def test_a_lockout_reopens_when_another_screen_is_delivered_and_the_alert_closes(store):
    _lock(store)
    assert _state(store) == "declined" and monitor.open_failure("screen") is not None
    assert screen_cmd.reopen_lockouts(store, OTHER) == [NAME]
    assert _state(store) == "queued" and monitor.open_failure("screen") is None


def test_a_lockout_stays_while_nothing_is_delivered(store):
    _lock(store)
    assert screen_cmd.reopen_lockouts(store, NAME) == [] and _state(store) == "declined"


def test_a_reopened_candidate_that_fails_again_is_locked_at_once(store):
    _lock(store)
    screen_cmd.reopen_lockouts(store, OTHER)
    assert screen_cmd.harness_errors(store, NAME) >= screen_cmd.HARNESS_ERRORS
    assert screen_cmd.harness_stuck(store, NAME, _verdict()).failure_class == reasons.HARNESS_ERROR
    assert screen_cmd.harness_stuck(store, NAME, _verdict()).reason == reasons.LIMIT


def test_a_delivered_screen_in_the_loop_reopens_the_lockout(store, monkeypatch):
    _lock(store)
    plan = [{"name": OTHER, "state": screen.READY, "candidate": OTHER, "modality": "llm", "why_not": ""}]
    monkeypatch.setattr(screen_cmd, "_screen_plan", lambda want: plan)
    monkeypatch.setattr(screen_cmd, "_release", lambda s, r: None)
    monkeypatch.setattr(memory, "check_model", lambda *a, **k: (True, ""))
    monkeypatch.setattr(screen, "argv", lambda r, **k: ["screen", r["name"]])
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: _Done())
    monkeypatch.setattr(measure_cmd, "_receipt_at", lambda out: {"summary": {"x": {"passed": 1}}})
    monkeypatch.setattr(screen, "outcome", lambda *a, **k: screen.decide_class(reasons.CONTENT_FAILED, "no"))
    cli._report_screen(argparse.Namespace(lane="", top=5, limit=5, run=True, json=False))
    assert _state(store) == "queued" and monitor.open_failure("screen") is None
