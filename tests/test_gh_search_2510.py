"""Budgeted, filtered GitHub searches for agent harnesses, tools and methods as idea sources. #2510 slice 3."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from harness import gh_search, github, paths
from harness import idea_sources as ideas
from harness import idea_yield as iy
from harness import memory_store as ms

FIX = Path(__file__).resolve().parent / "fixtures" / "ideas"
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc).timestamp()
API = "https://api.github.com/"
OPEN = ("mit", "apache-2.0")


def query(name="agents", proposes="harness", **kw):
    kw = {"min_stars": 100, "max_age_days": 90, "licenses": OPEN, **kw}
    return gh_search.Query(name, f"topic:{name}", proposes, **kw)


def source(q):
    return ideas.IdeaSource(q.source, q.url, kind="search", query=q)


def path_of(q):
    return q.url.removeprefix(API)


class Gh:
    """A github.Client whose requests are answered from fixtures, and counted."""

    def __init__(self, tmp_path, answers, budget=8, fail=None):
        self.calls = []
        self.answers, self.fail = answers, fail
        self.client = github.Client(cache=tmp_path / "gh", ttl_hours=12, runner=self.run, budget=budget)

    def run(self, path):
        self.calls.append(path)
        if self.fail:
            raise self.fail
        return (FIX / self.answers[path]).read_text(encoding="utf-8")


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def run(conn, tmp_path, queries, answers, **kw):
    gh = Gh(tmp_path, {path_of(q): f for q, f in zip(queries, answers)}, kw.pop("budget", 8), kw.pop("fail", None))
    got = ideas.sweep(conn, listings=[source(q) for q in queries], cache_dir=tmp_path, pacer=ideas.Pacer(sleep=lambda s: None),
                      now=NOW, gh=gh.client, **kw)
    return {t.source: t for t in got}, gh


def names(conn, like="%"):
    return sorted(r[0] for r in conn.execute("SELECT name FROM proposals WHERE name LIKE ?", (like,)))


def test_the_shipped_queries_cover_harnesses_tools_and_methods_with_a_floor_on_stars_and_recency():
    got = gh_search.load()
    assert {q.proposes for q in got} == {"harness", "tool", "technique"}
    assert len({q.source for q in got}) == len(got) and all(q.min_stars > 0 and q.max_age_days > 0 and q.licenses for q in got)


@pytest.mark.parametrize("row, fragment", [
    ({"name": "Bad Name", "q": "topic:x"}, "lower-case"),
    ({"name": "x", "q": "  "}, "names no q"),
    ({"name": "x", "q": "topic:x", "proposes": "model", "min_stars": 1, "max_age_days": 1}, "not one of"),
    ({"name": "x", "q": "topic:x", "proposes": "tool", "min_stars": -1, "max_age_days": 1}, "min_stars"),
    ({"name": "x", "q": "topic:x", "proposes": "tool", "min_stars": 1}, "max_age_days"),
    ({"name": "x", "q": "topic:x", "proposes": "tool", "max_age_days": 1}, "min_stars"),
    ({"name": "x", "q": "topic:x", "proposes": "tool", "min_stars": "many", "max_age_days": 1}, "min_stars"),
    ({"name": "x", "q": "topic:x", "proposes": "tool", "min_stars": 1, "max_age_days": 1, "licenses": "mit"}, "licenses"),
    ({"name": "x", "q": "topic:x", "min_stars": 1, "max_age_days": 1}, "not one of"),
])
def test_a_malformed_query_is_refused_naming_it(tmp_path, row, fragment):
    f = tmp_path / "q.yaml"
    f.write_text(json.dumps({"queries": [row]}), encoding="utf-8")
    with pytest.raises(ValueError, match=fragment):
        gh_search.load(f)


def test_a_query_name_used_twice_is_refused(tmp_path):
    f = tmp_path / "q.yaml"
    f.write_text(json.dumps({"queries": [{"name": "x", "q": "a", "proposes": "tool", "min_stars": 1, "max_age_days": 1}] * 2}), encoding="utf-8")
    with pytest.raises(ValueError, match="twice"):
        gh_search.load(f)


def test_a_file_in_the_home_replaces_the_shipped_queries():
    (paths.home() / gh_search.OVERRIDE_FILE).write_text(
        "licenses: [MIT]\nqueries:\n  - {name: only-one, q: 'topic:only', proposes: tool, min_stars: 7, max_age_days: 9}\n", encoding="utf-8")
    got = gh_search.load()
    assert [(q.source, q.min_stars, q.licenses) for q in got] == [("tool-search-only-one", 7, ("mit",))]


def test_the_query_carries_its_star_floor_and_is_url_safe():
    url = query("a b", min_stars=250).url
    assert url.startswith(API + "search/repositories?q=topic:a+b+stars:>=250&") and " " not in url
    assert "%22" in gh_search.Query("x", 'agent "harness" in:name', "harness", 1, 30).url


def test_a_repo_is_dropped_for_few_stars_a_stale_push_a_licence_off_the_list_a_fork_or_no_licence(conn, tmp_path):
    q = query()
    got, gh = run(conn, tmp_path, [q], ["github_search_filters.json"])
    t = got[q.source]
    assert names(conn, "harness:%") == ["harness:acme/agent-kit", "harness:acme/gpt-agent"]
    assert (t.read, t.new, t.filtered, t.requests) == (7, 2, 5, 1)
    listing = gh_search.parse(json.loads((FIX / "github_search_filters.json").read_text(encoding="utf-8")), q, NOW)
    assert listing.why == {"stars": 1, "age": 1, "license": 2, "fork": 1}
    assert "5 filtered by stars, age or licence" in ideas.line(t)


def test_an_empty_licence_list_admits_any_licence_but_still_drops_a_repo_with_none_named_in_a_list():
    data = json.loads((FIX / "github_search_filters.json").read_text(encoding="utf-8"))
    anything = gh_search.parse(data, query(licenses=()), NOW)
    assert "harness:acme/closed-agent" in [i.name for i in anything] and "harness:acme/unlicensed-agent" in [i.name for i in anything]


def test_the_sweep_spends_no_more_than_its_budget_and_defers_the_rest(conn, tmp_path):
    qs = [query("one"), query("two"), query("three")]
    got, gh = run(conn, tmp_path, qs, ["github_search_coding_agent.json"] * 3, budget=2)
    assert len(gh.calls) == 2
    third = got[qs[2].source]
    assert third.deferred and "budget" in third.error and third.requests == 0
    assert gh.client.spent == 2


def test_an_answer_read_inside_its_lifetime_is_free_on_the_next_sweep(conn, tmp_path):
    q = query()
    _, first = run(conn, tmp_path, [q], ["github_search_coding_agent.json"], budget=1)
    assert len(first.calls) == 1
    got, again = run(conn, tmp_path, [q], ["github_search_coding_agent.json"], budget=0)
    assert again.calls == [] and got[q.source].requests == 0 and not got[q.source].error and got[q.source].duplicate == 2


def test_a_rate_limited_search_stops_the_others_asking_and_is_deferred_not_failed(conn, tmp_path):
    qs = [query("one"), query("two"), query("three")]
    got, gh = run(conn, tmp_path, qs, ["github_search_coding_agent.json"] * 3, fail=github.GitHubError("gh api: HTTP 403: API rate limit exceeded"))
    assert len(gh.calls) == 1 and got[qs[0].source].requests == 1 and got[qs[1].source].requests == 0
    assert all(got[q.source].deferred and got[q.source].error for q in qs)
    assert conn.execute("SELECT COUNT(*) FROM sources WHERE kind = ? AND last_error <> ''", (ideas.KIND,)).fetchone()[0] == 3


def test_an_unreachable_search_is_one_source_failed_and_the_others_still_read(conn, tmp_path):
    q = query("one")
    gh = Gh(tmp_path, {path_of(q): "github_search_coding_agent.json"})
    broken = query("two")
    got = {t.source: t for t in ideas.sweep(conn, listings=[source(broken), source(q)], cache_dir=tmp_path,
                                            pacer=ideas.Pacer(sleep=lambda s: None), now=NOW, gh=gh.client)}
    assert got[broken.source].error and not got[broken.source].deferred
    assert got[q.source].new == 1


def test_a_tool_query_proposes_a_tool_and_a_method_query_a_technique(conn, tmp_path):
    tool, method = query("runtimes", "tool"), query("prompting", "technique")
    got, _ = run(conn, tmp_path, [tool, method], ["github_search_filters.json", "github_search_filters.json"])
    assert names(conn, "tool:%") == ["tool:acme/agent-kit", "tool:acme/gpt-agent"]
    assert got[tool.source].proposal == "tool"
    row = conn.execute("SELECT category FROM proposals WHERE name = 'tool:acme/agent-kit'").fetchone()
    assert row[0] == "tool"
    assert not names(conn, "harness:%")
    assert got[method.source].new == 0 and got[method.source].duplicate == 2


def test_a_method_query_records_a_technique_only_when_its_prose_names_a_lane(conn, tmp_path):
    method = query("prompting", "technique")
    got, _ = run(conn, tmp_path, [method], ["github_search_method.json"])
    t = got[method.source]
    assert (t.new, t.skipped) == (1, 1) and names(conn, "post:%") == ["post:github.com/acme/self-consistency"]
    assert conn.execute("SELECT category FROM proposals WHERE name LIKE 'post:%'").fetchone()[0] == "technique"
    assert not names(conn, "tool:%") and not names(conn, "harness:%")


def test_a_repo_two_queries_both_find_is_one_proposal_and_a_known_url_is_a_duplicate(conn, tmp_path):
    ms.record(conn, ms.Seen(name="post:github.com/acme/gpt-agent", source="x", url="https://github.com/acme/gpt-agent/",
                            why="Another agent", category=ms.TECHNIQUE, description="x"), at=NOW - 86400)
    one, two = query("one"), query("two")
    got, _ = run(conn, tmp_path, [one, two], ["github_search_filters.json"] * 2)
    assert names(conn, "harness:%") == ["harness:acme/agent-kit"]
    assert (got[one.source].new, got[one.source].duplicate) == (1, 1)
    assert (got[two.source].new, got[two.source].duplicate) == (0, 2)


def test_the_source_line_and_the_yield_line_say_new_duplicate_routed_and_what_reached_triage(conn, tmp_path):
    q = query()
    got, _ = run(conn, tmp_path, [q], ["github_search_coding_agent.json"])
    t = got[q.source]
    assert (t.new, t.duplicate, t.routed) == (1, 1, 1)
    said = ideas.line(t)
    assert "4 read, 1 new, 1 duplicate, 1 routed to a lane" in said and said.endswith("(harness proposals)")
    pid = conn.execute("SELECT id FROM proposals WHERE name = 'harness:openhands/openhands'").fetchone()[0]
    conn.execute("INSERT INTO candidates (proposal_id, spec, receipt_key, lane, created_at) VALUES (?, 'oh@1', 'k', 'agent', 0)", (pid,))
    conn.commit()
    y = iy.measure(conn, NOW + 3600)[q.source]
    assert (y.proposals, y.triaged, y.routed) == (1, 1, 1)
    assert "1 proposed, 1 triaged, 1 routed to a crossing" in iy.line(y)


def test_a_bad_query_file_is_one_failed_row_and_the_other_sources_are_still_read(conn, tmp_path, monkeypatch):
    def broken(path=None):
        raise ValueError("idea_searches.yaml query 2: name 'X' must be lower-case words joined by hyphens")
    monkeypatch.setattr(gh_search, "load", broken)
    got = {t.source: t for t in ideas.sweep(conn, cache_dir=tmp_path, pacer=ideas.Pacer(sleep=lambda s: None), now=NOW)}
    assert "lower-case" in got["gh-search-config"].error
    assert "arxiv-cs-cl-se" in got and not any(s.startswith(("harness-search-", "tool-search-")) for s in got)


@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="harness/gh_search.py:_gh:_gh")
def test_the_default_runner_goes_through_the_refuse_seam_and_asks_no_one(conn, tmp_path):
    q = query()
    got = {t.source: t for t in ideas.sweep(conn, listings=[source(q)], cache_dir=tmp_path, pacer=ideas.Pacer(sleep=lambda s: None), now=NOW)}
    assert "a test asked a real registry" in got[q.source].error and not names(conn, "harness:%")


@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="harness/gh_search.py:client.runner:_gh")
def test_every_request_waits_its_turn_at_the_pacer(tmp_path, monkeypatch):
    waits, sent = [], []

    class Spy(ideas.Pacer):
        def wait(self, url):
            waits.append(url)
    monkeypatch.setattr(gh_search, "_gh", lambda path: sent.append(path) or '{"items": []}')
    client = gh_search.client(tmp_path / "paced", Spy(sleep=lambda s: None), budget=3)
    client.get("search/repositories?q=a")
    client.get("search/repositories?q=b")
    assert len(waits) == 2 and sent == ["search/repositories?q=a", "search/repositories?q=b"]


def test_the_sweeps_own_client_is_sized_by_the_budget_knob(tmp_path, monkeypatch):
    monkeypatch.setattr(gh_search, "BUDGET", 3)
    assert gh_search.client(tmp_path, ideas.Pacer(sleep=lambda s: None)).budget == 3
    assert gh_search.client(tmp_path, ideas.Pacer(sleep=lambda s: None), budget=5).budget == 5


def test_a_tool_is_routed_by_its_prose_not_taken_for_an_agent_harness(conn, tmp_path):
    tool = query("runtimes", "tool")
    got, _ = run(conn, tmp_path, [tool], ["github_search_method.json"])
    lanes = dict(conn.execute("SELECT name, lane FROM proposals WHERE name LIKE 'tool:%'").fetchall())
    assert lanes == {"tool:acme/self-consistency": "code", "tool:acme/calendar-widget": ""}
    assert (got[tool.source].new, got[tool.source].routed) == (2, 1)
