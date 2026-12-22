"""Claude Code workflow changes and agent harnesses as proposals through the idea sources (#2510 slice 2)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from harness import claude_news, feeds, gh_search, github, idea_sources as ideas
from harness import memory_store as ms

FIX = Path(__file__).resolve().parent / "fixtures" / "ideas"
CHANGELOG = ideas.IdeaSource("claude-code-changelog", claude_news.CHANGELOG_URL, kind="changelog")
AIDER = ideas.IdeaSource("harness-release-aider", "https://github.com/Aider-AI/aider/releases.atom", kind="harness-releases", repo="Aider-AI/aider")
MINI = ideas.IdeaSource("harness-release-mini-swe-agent", "https://github.com/SWE-agent/mini-swe-agent/releases.atom",
                        kind="harness-releases", repo="SWE-agent/mini-swe-agent")
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc).timestamp()
QUERY = gh_search.Query("coding-agent", "topic:coding-agent", "harness", 500, 90, licenses=("mit",))
SEARCH = ideas.IdeaSource(QUERY.source, QUERY.url, kind="search", query=QUERY)
FILES = {CHANGELOG.url: "claude_code_changelog.md", AIDER.url: "release_aider.xml", MINI.url: "release_mini_swe_agent.xml"}
API = "https://api.github.com/"


def gh_client(tmp_path, files=None, budget=8):
    served = {SEARCH.url.removeprefix(API): "github_search_coding_agent.json", **(files or {})}
    calls = []

    def runner(path):
        calls.append(path)
        return (FIX / served[path]).read_text(encoding="utf-8")
    client = github.Client(cache=tmp_path / "gh", ttl_hours=12, runner=runner, budget=budget)
    client.calls = calls
    return client


class Served:
    def __init__(self, files=None):
        self.files, self.calls = dict(FILES, **(files or {})), []

    def __call__(self, url):
        self.calls.append(url)
        return (FIX / self.files[url]).read_text(encoding="utf-8")


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def sweep(conn, tmp_path, listings, fetch=None, **kw):
    if any(s.kind == "search" for s in listings):
        kw.setdefault("now", NOW)
        kw.setdefault("gh", gh_client(tmp_path))
    return ideas.sweep(conn, listings=list(listings), fetch=fetch or Served(), cache_dir=tmp_path, pacer=ideas.Pacer(sleep=lambda s: None), **kw)


def by(tallies):
    return {t.source: t for t in tallies}


def rows(conn, like):
    return conn.execute("SELECT p.name, p.category, p.lane, p.lane_source, s.source, s.url, s.why FROM proposals p "
                        "JOIN sightings s ON s.proposal_id = p.id WHERE p.name LIKE ? ORDER BY p.name, s.id", (like,)).fetchall()


def test_a_changelog_entry_that_changes_a_workflow_is_a_workflow_proposal(conn, tmp_path):
    got = by(sweep(conn, tmp_path, [CHANGELOG]))["claude-code-changelog"]
    assert (got.read, got.new, got.routed, got.proposal) == (4, 4, 4, "workflow")
    names = {r["name"] for r in rows(conn, "workflow:%")}
    assert names == {"workflow:claude-code@2.1.9:added-handoff-slash-command-to-write-a-summary",
                     "workflow:claude-code@2.1.8:added-subagent-worktrees-so-parallel-agents-edit-separate",
                     "workflow:claude-code@2.1.8:now-supports-mcp-servers-over-streamable-http",
                     "workflow:claude-code@2.0.1:added-headless-output-styles-for-the-sdk"}
    r = rows(conn, "workflow:claude-code@2.1.9:%")[0]
    assert (r["category"], r["lane"], r["source"]) == ("tool", "agent", "claude-code-changelog")
    assert r["url"] == "https://github.com/anthropics/claude-code/releases/tag/v2.1.9"


def test_a_fix_or_a_bare_tweak_is_not_a_workflow_change():
    texts = {"Fixed a crash when a hook printed nothing": False, "Improved startup speed on large repositories": False,
             "Updated the spinner colours": False, "Added `/handoff` slash command": True, "Changed plan mode to ask first": True}
    assert {t: claude_news.workflow_change(claude_news.Entry("1.0.0", t)) for t in texts} == texts


def test_only_the_newest_versions_of_the_changelog_are_read(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(ideas, "CHANGELOG_VERSIONS", 1)
    got = by(sweep(conn, tmp_path, [CHANGELOG]))["claude-code-changelog"]
    assert got.new == 1 and not rows(conn, "workflow:claude-code@2.1.8:%")


def test_two_entries_of_one_version_are_not_one_url(conn, tmp_path):
    sweep(conn, tmp_path, [CHANGELOG])
    again = by(sweep(conn, tmp_path, [CHANGELOG], fetch=Served()))["claude-code-changelog"]
    assert (again.new, again.duplicate) == (0, 4)
    assert len({r["name"] for r in rows(conn, "workflow:%")}) == 4


def test_a_new_entry_of_a_version_already_proposed_is_new_in_a_later_read(conn, tmp_path):
    sweep(conn, tmp_path, [CHANGELOG])
    text = (FIX / "claude_code_changelog.md").read_text(encoding="utf-8") + "\n- Added a `/review` slash command for pull requests\n"
    later = by(sweep(conn, tmp_path / "later", [CHANGELOG], fetch=lambda url: text))["claude-code-changelog"]
    assert (later.new, later.duplicate) == (1, 4)


def test_a_page_that_is_no_changelog_is_the_sources_failure_and_is_not_cached(conn, tmp_path):
    def blocked(url):
        return "<html>Access denied</html>"
    got = by(sweep(conn, tmp_path, [CHANGELOG], fetch=blocked))["claude-code-changelog"]
    assert got.error and not list(tmp_path.glob("*.md"))


def test_a_repo_found_by_search_is_one_harness_proposal_and_a_declared_one_is_a_duplicate(conn, tmp_path):
    got = by(sweep(conn, tmp_path, [SEARCH]))["harness-search-coding-agent"]
    assert (got.read, got.new, got.duplicate, got.filtered, got.requests, got.proposal) == (4, 1, 1, 2, 1, "harness")
    r = rows(conn, "harness:%")
    assert [(x["name"], x["category"], x["lane"], x["lane_source"], x["url"]) for x in r] == [
        ("harness:openhands/openhands", "tool", "agent", "tag", "https://github.com/OpenHands/OpenHands")]


def test_a_fork_an_archived_repo_and_an_error_body_are_no_listing():
    got = gh_search.parse(json.loads((FIX / "github_search_coding_agent.json").read_text(encoding="utf-8")), QUERY, NOW)
    assert [i.name for i in got] == ["harness:openhands/openhands", "harness:swe-agent/mini-swe-agent"]
    assert got.why == {"fork": 1, "archived": 1}
    with pytest.raises(feeds.FeedError):
        gh_search.parse(json.loads((FIX / "github_search_error.json").read_text(encoding="utf-8")), QUERY, NOW)


def test_a_harness_repo_is_one_proposal_however_many_releases_and_reads(conn, tmp_path):
    first = by(sweep(conn, tmp_path, [AIDER]))["harness-release-aider"]
    assert (first.read, first.new) == (1, 1)
    nxt = by(sweep(conn, tmp_path / "next", [AIDER], fetch=Served({AIDER.url: "release_aider_next.xml"})))["harness-release-aider"]
    assert (nxt.new, nxt.duplicate) == (0, 1)
    assert len(rows(conn, "harness:aider-ai/aider")) == 1
    assert len(conn.execute("SELECT 1 FROM proposals WHERE name LIKE 'harness:%'").fetchall()) == 1


def test_a_harness_declared_in_harnesses_yaml_is_a_duplicate_not_a_proposal(conn, tmp_path):
    got = by(sweep(conn, tmp_path, [MINI]))["harness-release-mini-swe-agent"]
    assert (got.new, got.duplicate) == (0, 1) and not rows(conn, "harness:%")


def test_a_harness_or_workflow_proposal_is_never_a_technique_for_triage_to_draft(conn, tmp_path):
    sweep(conn, tmp_path, [CHANGELOG, SEARCH, AIDER])
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE category = 'tool'").fetchone()[0] == 6
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE category = 'technique'").fetchone()[0] == 0


def test_the_per_source_line_says_what_kind_of_proposal(conn, tmp_path):
    got = by(sweep(conn, tmp_path, [CHANGELOG, SEARCH]))
    assert ideas.line(got["claude-code-changelog"]).endswith("4 routed to a lane (workflow proposals)")
    assert "(harness proposals)" in ideas.line(got["harness-search-coding-agent"])


def test_the_default_sources_include_the_changelog_the_harness_releases_and_searches():
    got = {s.name: s for s in ideas.sources()}
    assert got["claude-code-changelog"].kind == "changelog"
    assert {"harness-release-mini-swe-agent", "harness-release-aider", "harness-release-OpenHands", "harness-release-SWE-agent"} <= set(got)
    searches = [s for s in got.values() if s.kind == "search"]
    assert {"harness-search-coding-agent", "harness-search-swe-bench"} <= set(got)
    assert searches and all(s.url.startswith(API + "search/repositories?q=") and s.query for s in searches)


@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="harness/idea_sources.py:_fetch")
def test_a_test_that_reaches_the_default_fetch_for_any_new_source_is_refused():
    for src in (CHANGELOG, AIDER):
        with pytest.raises(RuntimeError, match="a test asked a real registry"):
            ideas._fetch(src.url)
    with pytest.raises(RuntimeError, match="a test asked a real registry"):
        gh_search._gh("search/repositories?q=topic:coding-agent")


def test_a_sweep_with_the_default_fetch_asks_no_one_and_records_each_source_failed(conn, tmp_path):
    got = ideas.sweep(conn, listings=[CHANGELOG, SEARCH], cache_dir=tmp_path, pacer=ideas.Pacer(sleep=lambda s: None))
    assert all(t.error for t in got) and not rows(conn, "workflow:%") and not rows(conn, "harness:%")
