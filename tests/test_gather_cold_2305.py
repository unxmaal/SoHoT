"""#2305: a status gather parses the case files once, and the prefilter's case gap reads that parse."""
from __future__ import annotations

import time

import pytest

from evals import core
from evals.core import Case
from harness import holdout, screen
from harness import memory_store as ms
from harness import status_page as sp

NOW = time.time()
CASES = [Case(id=f"c{i}", modality="code", prompt="p", methods=("exec",) if i % 2 else ()) for i in range(40)]
NO_FEATURES = lambda conn, now, q: {"rows": []}  # noqa: E731


@pytest.fixture
def parsed(monkeypatch):
    """core.load_cases stubbed to a fixed list, with its calls counted and the per-process case caches emptied."""
    calls = []

    def load(directory, private=False, listed=None):
        calls.append(str(directory))
        return list(CASES)
    monkeypatch.setattr(core, "load_cases", load)
    holdout._cases.cache_clear()
    holdout._splits.cache_clear()
    yield calls
    holdout._cases.cache_clear()
    holdout._splits.cache_clear()


def _gather(tmp_path):
    return sp.gather(NOW, connect=ms.connect, where=tmp_path, features=NO_FEATURES,
                     beat={"status": "finished", "started": NOW - 3600, "finished": NOW - 600, "rc": 0, "line": "ok"},
                     mon=lambda: {"installed": True, "running": True, "current": True, "webhook": True, "problems": [],
                                  "summary": []},
                     health=lambda lane: {"lane": lane, "spec": "m", "base": "http://127.0.0.1:1", "generating": True, "why": ""},
                     reach=lambda since, now: [], flow=lambda now: {"available": False, "why": "no transcripts"})


def test_a_gather_parses_the_shipped_case_files_once(parsed, tmp_path):
    _gather(tmp_path)
    assert parsed.count(str(screen.CASES)) == 1


def test_the_screen_and_the_splits_read_one_parse(parsed):
    with holdout.pinned(), screen.cases_held():
        splits = holdout.splits()
        got = screen._cases(str(screen.CASES))
        screen.case_gap("code", "mlx-community/x")
    assert got == tuple(CASES) and parsed.count(str(screen.CASES)) == 1
    assert sorted(splits["code"].dev + splits["code"].holdout) == sorted(c.id for c in CASES)


def test_a_lane_with_a_case_for_any_method_has_no_gap(parsed):
    with screen.cases_held():
        assert screen.case_gap("code", "mlx-community/x") == ""
        assert screen.case_gap("stt", "mlx-community/x") == ""


def test_a_method_no_case_takes_names_each_case(parsed, monkeypatch):
    only = [Case(id="a", modality="code", prompt="p", methods=("exec",)), Case(id="b", modality="code", prompt="p", methods=("run",))]
    monkeypatch.setattr(core, "load_cases", lambda directory, private=False, listed=None: list(only))
    holdout._cases.cache_clear()
    with screen.cases_held():
        gap = screen.case_gap("code", "mlx-community/x")
    assert gap == "no code case fits the llm method (a takes exec, b takes run)"


def test_a_case_added_between_two_reads_is_seen(parsed, tmp_path, monkeypatch):
    monkeypatch.setattr(screen, "CASES", tmp_path)
    first = screen._cases(str(tmp_path))
    (tmp_path / "new.yaml").write_text("id: n\n", encoding="utf-8")
    again = screen._cases(str(tmp_path))
    assert len(parsed) == 2 and first == again == tuple(CASES)


def test_the_screen_reuses_the_stamps_the_splits_took(parsed, monkeypatch):
    listed = []
    real = core.files
    monkeypatch.setattr(core, "files", lambda *a, **k: listed.append(1) or real(*a, **k))
    with holdout.pinned(), screen.cases_held():
        holdout.splits()
        before = len(listed)
        screen._cases(str(screen.CASES))
        screen.case_gap("code", "mlx-community/x")
    assert before >= 1 and len(listed) == before
