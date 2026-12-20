"""More idea sources: arXiv listings and GitHub releases as technique proposals, deduped, paced, cached, counted per source. #2510."""
from __future__ import annotations

import argparse
import contextlib
import io
import time
from pathlib import Path

import pytest

from harness import feeds, idea_sources as ideas
from harness import memory_store as ms
from harness.commands import discover as discover_cmd

FIX = Path(__file__).resolve().parent / "fixtures" / "ideas"
ARXIV = ideas.IdeaSource("arxiv-cs-cl-se", "https://export.arxiv.org/api/query?x")
LLAMA = ideas.IdeaSource("release-llama.cpp", "https://github.com/ggml-org/llama.cpp/releases.atom", label="llama.cpp")
FEEDS = {ARXIV.url: "arxiv_cs_cl_se.xml", LLAMA.url: "release_llama_cpp.xml"}


class Served:
    """A fetcher answering from the recorded listings, counting every request."""

    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def __call__(self, url):
        self.calls.append(url)
        if self.fail:
            raise self.fail
        return (FIX / FEEDS[url]).read_text(encoding="utf-8")


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def sweep(conn, tmp_path, listings=(ARXIV, LLAMA), fetch=None, **kw):
    kw.setdefault("pacer", ideas.Pacer(sleep=lambda s: None))
    return ideas.sweep(conn, listings=list(listings), fetch=fetch or Served(), cache_dir=tmp_path, **kw)


def by(tallies):
    return {t.source: t for t in tallies}


def test_a_listing_becomes_technique_proposals_in_the_papers_shape(conn, tmp_path):
    got = by(sweep(conn, tmp_path))
    a = got["arxiv-cs-cl-se"]
    assert (a.read, a.new, a.duplicate, a.skipped) == (4, 3, 0, 1)
    row = conn.execute("SELECT p.category, p.lane, p.description, s.source, s.url FROM proposals p "
                       "JOIN sightings s ON s.proposal_id = p.id WHERE p.name = 'arxiv:2612.01001'").fetchone()
    assert row["category"] == "technique" and row["source"] == "arxiv-cs-cl-se"
    assert row["url"] == "http://arxiv.org/abs/2612.01001v1"
    assert row["description"].startswith("Self-Debugging Loops for Repository-Level Code Generation. We study code")
    assert row["lane"] == "code"
    rel = conn.execute("SELECT p.category, s.url FROM proposals p JOIN sightings s ON s.proposal_id = p.id "
                       "WHERE p.name = 'release:ggml-org/llama.cpp@b10901'").fetchone()
    assert rel["category"] == "technique" and rel["url"].endswith("/releases/tag/b10901")


def test_an_entry_naming_no_lane_or_topic_is_read_and_not_recorded(conn, tmp_path):
    got = by(sweep(conn, tmp_path))
    assert got["arxiv-cs-cl-se"].skipped == 1
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE name = 'arxiv:2612.01004'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE name LIKE 'release:%b10900'").fetchone()[0] == 0


def test_a_paper_the_daily_papers_source_has_is_a_duplicate_with_a_second_sighting(conn, tmp_path):
    ms.record(conn, ms.Seen(name="arxiv:2610.07384", source="hf-daily-papers", url="https://huggingface.co/papers/2610.07384",
                            why="WildMatch", category=ms.TECHNIQUE))
    got = by(sweep(conn, tmp_path))
    assert got["arxiv-cs-cl-se"].duplicate == 1
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE name = 'arxiv:2610.07384'").fetchone()[0] == 1
    sources = {r[0] for r in conn.execute("SELECT s.source FROM sightings s JOIN proposals p ON p.id = s.proposal_id "
                                          "WHERE p.name = 'arxiv:2610.07384'")}
    assert sources == {"hf-daily-papers", "arxiv-cs-cl-se"}


def test_a_title_a_post_already_proposed_under_another_url_is_a_duplicate(conn, tmp_path):
    ms.record(conn, ms.Seen(name="post:blog.example/spec-decoding", source="simonwillison-entries",
                            url="https://blog.example/spec-decoding",
                            why="Speculative decoding with adaptive draft length for faster LLM inference!",
                            category=ms.TECHNIQUE))
    got = by(sweep(conn, tmp_path))
    assert got["arxiv-cs-cl-se"].duplicate == 1
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE name = 'arxiv:2612.01003'").fetchone()[0] == 0


def test_a_second_read_adds_no_proposal_and_counts_every_entry_a_duplicate(conn, tmp_path):
    sweep(conn, tmp_path)
    before = conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0]
    again = by(sweep(conn, tmp_path / "other"))
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == before
    assert again["arxiv-cs-cl-se"].new == 0 and again["arxiv-cs-cl-se"].duplicate == 3


def test_the_per_source_line_names_read_new_duplicate_and_routed(conn, tmp_path):
    got = by(sweep(conn, tmp_path))
    line = ideas.line(got["release-llama.cpp"])
    assert line.startswith("  release-llama.cpp: 2 read, 1 new, 0 duplicate, ")
    assert "routed to a lane" in line


def test_a_cached_listing_is_not_fetched_again_until_it_is_old(conn, tmp_path):
    fetch = Served()
    now = time.time()
    sweep(conn, tmp_path, listings=[ARXIV], fetch=fetch, now=now)
    sweep(conn, tmp_path, listings=[ARXIV], fetch=fetch, now=now + 60)
    assert len(fetch.calls) == 1
    sweep(conn, tmp_path, listings=[ARXIV], fetch=fetch, now=now + ideas.CACHE_TTL_S + 60)
    assert len(fetch.calls) == 2


def test_requests_to_one_host_are_spaced_by_the_gap():
    slept, clock = [], [100.0]
    pacer = ideas.Pacer(gap_s=3.0, clock=lambda: clock[0], sleep=lambda s: slept.append(s) or clock.__setitem__(0, clock[0] + s))
    pacer.wait("https://export.arxiv.org/api/query?a")
    pacer.wait("https://export.arxiv.org/api/query?b")
    pacer.wait("https://github.com/x/y/releases.atom")
    assert slept == [3.0]


def test_a_block_page_is_not_cached_and_is_the_sources_failure(conn, tmp_path):
    got = by(sweep(conn, tmp_path, listings=[ARXIV, LLAMA], fetch=lambda url: "<html><body>blocked</body></html>"))
    assert got["arxiv-cs-cl-se"].error and "not a feed" in got["arxiv-cs-cl-se"].error
    assert list(tmp_path.glob("*.xml")) == []
    assert ms.source_row(conn, "arxiv-cs-cl-se")["last_status"] == "failed"
    assert "failed" in ideas.line(got["arxiv-cs-cl-se"])


def test_a_rate_limited_source_is_deferred_and_the_next_source_is_still_read(conn, tmp_path):
    def fetch(url):
        if url == ARXIV.url:
            raise feeds.RateLimitedFeed("HTTP 429", status=429)
        return (FIX / FEEDS[url]).read_text(encoding="utf-8")
    got = by(sweep(conn, tmp_path, fetch=fetch))
    assert got["arxiv-cs-cl-se"].deferred and got["release-llama.cpp"].new == 1
    assert ms.source_row(conn, "arxiv-cs-cl-se")["last_status"] == ms.DEFERRED


def test_one_source_records_at_most_max_new_per_read(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(ideas, "MAX_NEW", 1)
    got = by(sweep(conn, tmp_path, listings=[ARXIV]))
    assert got["arxiv-cs-cl-se"].new == 1


def test_the_default_sources_are_arxiv_and_the_pinned_runtimes_releases():
    got = {s.name: s.url for s in ideas.sources()}
    assert "cat:cs.CL" in got["arxiv-cs-cl-se"] and "cat:cs.SE" in got["arxiv-cs-cl-se"]
    assert got["release-llama.cpp"] == "https://github.com/ggml-org/llama.cpp/releases.atom"
    assert {"release-mlx", "release-mlx-lm", "release-litellm", "release-uv"} <= set(got)


def test_the_ideas_tier_is_in_the_sweep_and_prints_a_line_per_source(monkeypatch, conn, tmp_path):
    assert "ideas" in discover_cmd.SOURCE_TIERS
    monkeypatch.setattr(ideas, "sources", lambda: [ARXIV, LLAMA])
    monkeypatch.setattr(ideas, "_fetch", Served())
    monkeypatch.setattr(ideas, "PACER", ideas.Pacer(sleep=lambda s: None))
    monkeypatch.setattr(ideas, "CACHE_TTL_S", 0.0)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = discover_cmd.cmd_discover(argparse.Namespace(ideas=True, json=False))
    assert rc == 0
    text = out.getvalue()
    assert "arxiv-cs-cl-se: 4 read, 3 new" in text and "release-llama.cpp: 2 read, 1 new" in text


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/idea_sources.py:Known.__init__:sightings")
def test_a_technique_another_machine_sighted_is_a_duplicate_here(conn, tmp_path):
    from harness.memory_store.machines import remember_machine
    other = remember_machine(conn, {"fingerprint": "other-machine", "host": "other", "hw_model": "x", "os": "darwin", "arch": "arm64"})
    ms.record(conn, ms.Seen(name="post:blog.example/spec", source="simonwillison-entries", url="https://blog.example/spec",
                            why="Speculative Decoding with Adaptive Draft Length for Faster LLM Inference", category=ms.TECHNIQUE))
    conn.execute("UPDATE sightings SET machine_id = ?", (other,))
    conn.commit()
    got = by(sweep(conn, tmp_path, listings=[ARXIV]))
    assert got["arxiv-cs-cl-se"].duplicate == 1
