"""Per idea source yield over a rolling window, and the retirement of a source that routed none. #2510."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
from pathlib import Path

import pytest

from harness import adoption_state as st
from harness import idea_sources as ideas
from harness import idea_yield as iy
from harness import memory_store as ms
from harness import methods, paths
from harness.commands import discover as discover_cmd

M2 = {"fingerprint": "Mac14,12/macOS/arm64", "hw_model": "Mac14,12", "os": "macOS-26", "arch": "arm64", "memory_gb": 32.0,
      "accelerator": "unified 32GB", "runtimes": "cpu,mlx", "ceiling_gb": 22.0}
SCOPE = "a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null"
NOW = 1_800_000_000.0
DAY = 86400.0
FIX = Path(__file__).resolve().parent / "fixtures" / "ideas"
ARXIV = ideas.IdeaSource("arxiv-cs-cl-se", "https://export.arxiv.org/api/query?x")
LLAMA = ideas.IdeaSource("release-llama.cpp", "https://github.com/ggml-org/llama.cpp/releases.atom", label="llama.cpp")
HARNESS = ideas.IdeaSource("harness-release-aider", "https://github.com/Aider-AI/aider/releases.atom", kind="harness-releases", repo="Aider-AI/aider")


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def idea(conn, name, source, at, category=ms.TECHNIQUE):
    ms.record(conn, ms.Seen(name=name, source=source, url=f"https://x.test/{name}", why=name, category=category,
                            description="A pre-prompt for LLM replies" if category == ms.TECHNIQUE else name), at=at)
    return conn.execute("SELECT id FROM proposals WHERE name = ?", (name,)).fetchone()[0]


def triage(conn, pid, method="plan", outcome="prompt"):
    conn.execute("INSERT INTO technique_triage (proposal_id, outcome, method, why, template, drafted_by, triaged_at, draft_version) "
                 "VALUES (?, ?, ?, 'w', '', 'm', 0, 1)", (pid, outcome, method))
    conn.commit()


def cross(conn, method, spec):
    ms.record(conn, ms.Seen(name=f"{method}:{spec}", source="triage", kind=methods.CROSSING_KIND), at=NOW)


def sweep(conn, tmp_path, listings, fetch, now=NOW):
    return ideas.sweep(conn, listings=list(listings), fetch=fetch, cache_dir=tmp_path, pacer=ideas.Pacer(sleep=lambda s: None), now=now)


def served(url):
    served.calls.append(url)
    return (FIX / "arxiv_cs_cl_se.xml").read_text(encoding="utf-8")


served.calls = []


def stale_arxiv(conn, routed=False):
    """Three arXiv proposals a week and a day old, each triaged, none routed unless asked."""
    for i in range(3):
        pid = idea(conn, f"arxiv:2610.0000{i}", ARXIV.name, NOW - 2 * DAY)
        triage(conn, pid, outcome="engine", method="")
    idea(conn, "arxiv:2610.99999", ARXIV.name, NOW - 8 * DAY)
    if routed:
        pid = idea(conn, "arxiv:2610.00050", ARXIV.name, NOW - DAY)
        triage(conn, pid)
        cross(conn, "plan", "extract")


def test_yield_counts_proposals_triaged_routed_and_won_per_source(conn, monkeypatch):
    a = idea(conn, "arxiv:2610.00001", ARXIV.name, NOW - DAY)
    b = idea(conn, "arxiv:2610.00002", ARXIV.name, NOW - DAY)
    idea(conn, "arxiv:2610.00003", ARXIV.name, NOW - DAY)
    triage(conn, a)
    triage(conn, b, outcome="engine", method="")
    cross(conn, "plan", "extract")
    monkeypatch.setattr(st, "history", lambda conn, **kw: [{"move": st.ADOPT, "spec": "plan:extract"}])
    h = idea(conn, "harness:aider", HARNESS.name, NOW - DAY, category=ms.TOOL)
    conn.execute("INSERT INTO candidates (proposal_id, spec, receipt_key, lane, created_at) VALUES (?, 'aider@1', 'k', 'agent', 0)", (h,))
    conn.commit()
    idea(conn, "release:llama.cpp@b1", LLAMA.name, NOW - DAY)
    got = iy.measure(conn, NOW)
    assert (got[ARXIV.name].proposals, got[ARXIV.name].triaged, got[ARXIV.name].routed, got[ARXIV.name].won) == (3, 2, 1, 1)
    assert got[ARXIV.name].undecided == 1
    assert (got[HARNESS.name].proposals, got[HARNESS.name].triaged, got[HARNESS.name].routed, got[HARNESS.name].won) == (1, 1, 1, 0)
    assert (got[LLAMA.name].proposals, got[LLAMA.name].routed) == (1, 0)


def test_the_window_includes_its_start_and_not_a_second_before(conn):
    idea(conn, "arxiv:2610.00001", ARXIV.name, NOW - 7 * DAY)
    idea(conn, "arxiv:2610.00002", ARXIV.name, NOW - 7 * DAY - 1)
    assert iy.measure(conn, NOW)[ARXIV.name].proposals == 1
    assert iy.measure(conn, NOW, days=14)[ARXIV.name].proposals == 2


def test_a_proposal_counts_for_the_source_that_sighted_it_first(conn):
    idea(conn, "arxiv:2610.00001", ARXIV.name, NOW - 2 * DAY)
    idea(conn, "arxiv:2610.00001", LLAMA.name, NOW - DAY)
    got = iy.measure(conn, NOW)
    assert got[ARXIV.name].proposals == 1 and LLAMA.name not in got


def test_a_source_with_a_full_window_and_none_routed_is_retired_and_not_read(conn, tmp_path):
    stale_arxiv(conn)
    served.calls = []
    got = {t.source: t for t in sweep(conn, tmp_path, [ARXIV], served)}
    assert served.calls == [] and "none routed to a measurable crossing" in got[ARXIV.name].retired
    row = ms.source_row(conn, ARXIV.name)
    assert row["enabled"] == 0 and row["retired"] == got[ARXIV.name].retired
    assert ideas.line(got[ARXIV.name]).startswith(f"  {ARXIV.name}: retired, not read: produced 3 proposal(s) in 7 days")
    sweep(conn, tmp_path, [ARXIV], served, now=NOW + DAY)
    assert served.calls == []


@pytest.mark.parametrize("why", ["a routed proposal", "a young source", "a proposal awaiting triage", "a harness source", "no proposals"])
def test_a_source_that_has_not_failed_a_full_window_is_read(conn, tmp_path, why):
    source = ARXIV
    if why == "a routed proposal":
        stale_arxiv(conn, routed=True)
    elif why == "a young source":
        triage(conn, idea(conn, "arxiv:2610.00001", ARXIV.name, NOW - DAY), outcome="engine", method="")
    elif why == "a proposal awaiting triage":
        stale_arxiv(conn)
        idea(conn, "arxiv:2610.00060", ARXIV.name, NOW - DAY)
    elif why == "a harness source":
        source = HARNESS
        idea(conn, "harness:old", HARNESS.name, NOW - 9 * DAY, category=ms.TOOL)
        idea(conn, "harness:new", HARNESS.name, NOW - DAY, category=ms.TOOL)
    served.calls = []
    got = sweep(conn, tmp_path, [source], served)[0]
    assert got.retired == "" and served.calls == [source.url]
    assert ms.source_row(conn, source.name)["retired"] == ""


def test_the_config_reads_a_retired_source_again(conn, tmp_path, monkeypatch):
    stale_arxiv(conn)
    sweep(conn, tmp_path, [ARXIV], served)
    monkeypatch.setattr(paths, "home", lambda: tmp_path)
    (tmp_path / iy.KEEP_FILE).write_text(json.dumps({"keep": [ARXIV.name]}), encoding="utf-8")
    served.calls = []
    got = sweep(conn, tmp_path, [ARXIV], served, now=NOW + DAY)[0]
    assert got.retired == "" and served.calls == [ARXIV.url]
    row = ms.source_row(conn, ARXIV.name)
    assert row["enabled"] == 1 and row["retired"] == ""


def test_a_keep_list_that_is_no_list_is_refused(tmp_path):
    f = tmp_path / iy.KEEP_FILE
    f.write_text(json.dumps({"keep": "arxiv-cs-cl-se"}), encoding="utf-8")
    with pytest.raises(ValueError, match="list of source names"):
        iy.keep(f)
    assert iy.keep(tmp_path / "none.json") == set()


def test_the_discovery_report_shows_each_sources_yield_and_a_retirement(conn, tmp_path, monkeypatch):
    stale_arxiv(conn)
    idea(conn, "release:llama.cpp@b1", LLAMA.name, NOW - DAY)
    monkeypatch.setattr(ideas, "sources", lambda: [ARXIV, LLAMA])
    monkeypatch.setattr(ideas, "_fetch", lambda url: (FIX / "release_llama_cpp.xml").read_text(encoding="utf-8"))
    monkeypatch.setattr(ideas.time, "time", lambda: NOW)
    monkeypatch.setattr(ms, "connect", lambda *a, **k: conn)
    monkeypatch.setattr(conn, "close", lambda: None)
    monkeypatch.setattr(ideas, "PACER", ideas.Pacer(sleep=lambda s: None))
    monkeypatch.setattr(paths, "home", lambda: tmp_path)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        discover_cmd._report_ideas(argparse.Namespace())
    text = out.getvalue()
    assert f"{ARXIV.name}: retired, not read" in text
    assert "7 d: 3 proposed, 3 triaged, 0 routed to a crossing, 0 won" in text
    assert "7 d: 1 proposed, 0 triaged" in text


@pytest.mark.gauntlet(SCOPE, site="harness/idea_yield.py:measure:sightings")
@pytest.mark.gauntlet(SCOPE, site="harness/idea_yield.py:measure:verdicts")
def test_a_proposal_another_machine_sighted_and_measured_counts_for_its_source(conn):
    m2 = ms.remember_machine(conn, M2)
    idea(conn, "arxiv:2610.00001", ARXIV.name, NOW - DAY)
    h = idea(conn, "harness:aider", HARNESS.name, NOW - DAY, category=ms.TOOL)
    conn.execute("UPDATE sightings SET machine_id = ?", (m2,))
    conn.execute("INSERT INTO verdicts (proposal_id, outcome, tier, decided_at, machine_id) VALUES (?, 'measured', 'measure', 0, ?)", (h, m2))
    conn.commit()
    got = iy.measure(conn, NOW)
    assert got[ARXIV.name].proposals == 1 and (got[HARNESS.name].proposals, got[HARNESS.name].triaged) == (1, 1)


@pytest.mark.gauntlet("a-decision-read-back-out-of-a-sentence-the-code-wrote", site="harness/idea_yield.py:measure:outcome")
def test_a_legacy_other_row_is_not_triaged_and_a_refused_one_is_triaged_and_routes_nothing(conn):
    triage(conn, idea(conn, "arxiv:2610.00001", ARXIV.name, NOW - DAY), outcome="other", method="plan")
    triage(conn, idea(conn, "arxiv:2610.00002", ARXIV.name, NOW - DAY), outcome="refused", method="")
    cross(conn, "plan", "extract")
    got = iy.measure(conn, NOW)[ARXIV.name]
    assert (got.proposals, got.triaged, got.routed) == (2, 1, 0)
