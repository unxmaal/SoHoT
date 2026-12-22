"""More idea sources: arXiv, GitHub releases and searches, and the Claude Code changelog as deduped, counted technique, harness and workflow proposals (#2510)."""
from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

KIND = "ideas"
ARXIV_API = ("https://export.arxiv.org/api/query?search_query=cat:cs.CL+OR+cat:cs.SE"
             "&sortBy=submittedDate&sortOrder=descending&max_results=50")
RELEASES = "https://github.com/{repo}/releases.atom"
#: The runtimes and tools this project pins, read for what a release note says it can now do.
RELEASE_REPOS = ("ggml-org/llama.cpp", "ml-explore/mlx", "ml-explore/mlx-lm", "BerriAI/litellm", "astral-sh/uv")
#: The most new proposals one source records in one read; the rest are cut and counted.
MAX_NEW = 8
#: Agent harnesses whose releases are read: a repo becomes one harness proposal, its releases its sightings.
HARNESS_REPOS = ("SWE-agent/mini-swe-agent", "Aider-AI/aider", "OpenHands/OpenHands", "SWE-agent/SWE-agent")
#: Newest Claude Code changelog versions whose workflow entries are read.
CHANGELOG_VERSIONS = 5
#: How a proposal that is no technique is named and told apart; both are proposed in the tool category.
HARNESS, WORKFLOW, TOOL = "harness", "workflow", "tool"
HARNESS_LANE = "agent"
#: Seconds between two requests to one host; arXiv asks for three.
MIN_GAP_S = 3.0
#: Seconds a cached listing is reused before the source is asked again.
CACHE_TTL_S = 12 * 3600.0


@dataclass(frozen=True)
class IdeaSource:
    name: str
    url: str
    #: Prefixed to each title, so two repos' same tag are not one title.
    label: str = ""
    #: atom, harness-releases, search or changelog: how the cached text is read.
    kind: str = "atom"
    #: The GitHub repo a harness-releases source is about.
    repo: str = ""
    #: The configured gh_search.Query a search source runs.
    query: object = None


def sources(searches=None) -> list[IdeaSource]:
    """Every source; the GitHub searches are the configured queries unless a list is given."""
    from harness import claude_news, gh_search
    searches = gh_search.load() if searches is None else searches
    return ([IdeaSource("arxiv-cs-cl-se", ARXIV_API)]
            + [IdeaSource("release-" + repo.split("/")[1], RELEASES.format(repo=repo), label=repo.split("/")[1]) for repo in RELEASE_REPOS]
            + [IdeaSource("claude-code-changelog", claude_news.CHANGELOG_URL, kind="changelog")]
            + [IdeaSource("harness-release-" + repo.split("/")[1], RELEASES.format(repo=repo), kind="harness-releases", repo=repo)
               for repo in HARNESS_REPOS]
            + [IdeaSource(q.source, q.url, kind="search", query=q) for q in searches])


@dataclass
class Idea:
    title: str
    url: str
    summary: str = ""
    #: "" a technique, else HARNESS or WORKFLOW; then the proposal's own name.
    proposal: str = ""
    name: str = ""


@dataclass
class Tally:
    """What one source's read came to: the per-source line of the report."""
    source: str
    read: int = 0
    new: int = 0
    duplicate: int = 0
    routed: int = 0
    skipped: int = 0
    error: str = ""
    deferred: bool = False
    #: Repos a search read and dropped for stars, age, licence or being a fork or archived, and the requests it sent.
    filtered: int = 0
    requests: int = 0
    proposal: str = ""
    seen: list = field(default_factory=list)
    #: Why the source is retired and was not read, "" while it is read.
    retired: str = ""
    #: The source's yield over the window, as the report prints it.
    yielded: str = ""


def normal_title(title: str) -> str:
    """A title as one key: lower case, letters and digits only, single spaces."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(title or "").lower()).split())


def parse(text: str) -> list[Idea]:
    """Atom entries as ideas; summary or content is the body. A block page parses as HTML and raises here."""
    from harness import feeds
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise feeds.FeedError(f"not a feed: {exc}") from exc
    if root.tag.rsplit("}", 1)[-1].lower() != "feed":
        raise feeds.FeedError(f"not a feed: root element is <{root.tag.rsplit('}', 1)[-1]}>")
    out = []
    for e in root.findall("a:entry", feeds.ATOM):
        link = next((x.get("href", "") for x in e.findall("a:link", feeds.ATOM) if x.get("rel", "alternate") == "alternate"), "")
        body = e.findtext("a:summary", default="", namespaces=feeds.ATOM) or e.findtext("a:content", default="", namespaces=feeds.ATOM) or ""
        out.append(Idea(title=" ".join(feeds.strip_html(e.findtext("a:title", default="", namespaces=feeds.ATOM) or "").split()),
                        url=link or (e.findtext("a:id", default="", namespaces=feeds.ATOM) or ""),
                        summary=" ".join(feeds.strip_html(body).split())))
    return [i for i in out if i.url and i.title]


def _harness_repo(url: str) -> str:
    m = re.search(r"github\.com/([^/]+/[^/#?]+)", url)
    return m.group(1) if m else ""


def _harness_idea(repo: str, title: str, url: str, summary: str) -> Idea:
    return Idea(title=title, url=url, summary=summary, proposal=HARNESS, name=f"harness:{repo}")


def parse_changelog(text: str) -> list[Idea]:
    """The workflow-changing entries of the newest changelog versions as workflow ideas."""
    from harness import claude_news, feeds
    try:
        entries = claude_news.workflow_entries(text, CHANGELOG_VERSIONS)
    except ValueError as exc:
        raise feeds.FeedError(str(exc)) from exc
    out = []
    for e in entries:
        slug = "-".join(normal_title(e.text).split()[:8])
        out.append(Idea(title=e.text, url=f"https://github.com/anthropics/claude-code/releases/tag/v{e.version}",
                        summary=f"Claude Code {e.version} changelog", proposal=WORKFLOW,
                        name=f"workflow:claude-code@{e.version}:{slug}"))
    return out


def parse_listing(src: IdeaSource, text: str) -> list[Idea]:
    """The source's text as ideas, by how its kind is read."""
    if src.kind == "changelog":
        return parse_changelog(text)
    ideas = parse(text)
    if src.kind == "harness-releases":
        return [_harness_idea(src.repo.lower(), f"{src.repo}: {i.title}", f"https://github.com/{src.repo}", i.summary) for i in ideas[:1]]
    return _labelled(ideas, src)


class Pacer:
    """One request at a time per host, MIN_GAP_S apart."""

    def __init__(self, gap_s: float | None = None, clock=time.monotonic, sleep=time.sleep):
        self.gap_s = MIN_GAP_S if gap_s is None else gap_s
        self.clock, self.sleep = clock, sleep
        self.last: dict = {}

    def wait(self, url: str) -> None:
        host = urlparse(url).hostname or ""
        ahead = self.last.get(host, float("-inf")) + self.gap_s - self.clock()
        if ahead > 0:
            self.sleep(ahead)
        self.last[host] = self.clock()


def _labelled(ideas: list, src: IdeaSource) -> list:
    for i in ideas:
        i.title = f"{src.label} {i.title}" if src.label else i.title
    return ideas


def _fetch(url: str) -> str:
    """One request through feeds.fetch. Refused in tests."""
    from harness import feeds
    return feeds.fetch(url)


EXTENSION = {"changelog": "md"}


def read_listing(src: IdeaSource, fetch=None, cache_dir: Path | None = None, pacer: Pacer | None = None,
                 now: float | None = None) -> list[Idea]:
    """The source's entries from a cached copy younger than CACHE_TTL_S, else one paced fetch; a page that does not parse is never cached."""
    from harness import paths
    cache_dir = Path(cache_dir or (paths.home() / "cache" / "ideas"))
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / f"{re.sub(r'[^A-Za-z0-9_-]', '_', src.name)}.{EXTENSION.get(src.kind, 'xml')}"
    now = time.time() if now is None else float(now)
    if cached.exists() and now - cached.stat().st_mtime < CACHE_TTL_S:
        return parse_listing(src, cached.read_text(encoding="utf-8"))
    (pacer or PACER).wait(src.url)
    text = (fetch or _fetch)(src.url)
    ideas = parse_listing(src, text)
    cached.write_text(text, encoding="utf-8")
    return ideas


PACER = Pacer()


class Known:
    """What the store already holds as techniques, harnesses and workflows, by name, URL and normalized title; a declared harness counts by its source."""

    def __init__(self, conn):
        from harness import harnesses
        self.names: set = set()
        self.urls: set = set()
        self.titles: set = set()
        for r in conn.execute("SELECT name FROM proposals WHERE category IN ('technique', 'tool')"):
            self.names.add(r["name"])
        for r in conn.execute("SELECT p.name, s.url, s.why FROM sightings s JOIN proposals p ON p.id = s.proposal_id "
                              "WHERE p.category IN ('technique', 'tool')"):
            if not r["name"].startswith(WORKFLOW + ":"):
                self.urls.add(self._url(r["url"]))
            self.titles.add(normal_title(r["why"]))
        for h in harnesses.load():
            if h.source != harnesses.IN_REPO:
                self.urls.add(self._url(h.source))

    @staticmethod
    def _url(url: str) -> str:
        from harness import technique_triage as tt
        return tt.key_of(url)

    def add(self, name: str, url: str, title: str) -> None:
        self.names.add(name)
        if not name.startswith(WORKFLOW + ":"):
            self.urls.add(self._url(url))
        self.titles.add(normal_title(title))



def name_of(url: str, idea: Idea | None = None) -> str:
    """The proposal an idea is: its own name when it has one, arxiv:<id> for a paper, release:<repo>@<tag> for a GitHub release, else post:<host and path>."""
    if idea is not None and idea.name:
        return idea.name
    from harness import posts
    m = re.search(r"github\.com/([^/]+/[^/]+)/releases/tag/([^/?#]+)", url)
    return f"release:{m.group(1)}@{m.group(2)}" if m else posts.name_of(url)


def seen_of(idea: Idea, source: str):
    """One idea as a technique sighting in the shape papers.proposal writes."""
    from harness import feeds, papers
    from harness import memory_store as ms
    lane = (papers.lane_of(idea.title, idea.summary) if idea.proposal == TOOL
            else HARNESS_LANE if idea.proposal else papers.lane_of(idea.title, idea.summary))
    name = name_of(idea.url, idea)
    if len(f"{idea.title}. {idea.summary}") > papers.DESCRIPTION_CHARS:
        from harness import cuts
        cuts.cut("papers_description_chars", f"{name}: the entry kept to its head")
    return ms.Seen(name=name, source=source, url=idea.url, why=idea.title[:160],
                   relevance=feeds.relevance(f"{idea.title} {idea.summary}"), lane=lane,
                   lane_source=("tag" if idea.proposal == HARNESS else "prose") if lane else "",
                   description=f"{idea.title}. {idea.summary}"[:papers.DESCRIPTION_CHARS],
                   category=ms.TOOL if idea.proposal else ms.TECHNIQUE)


def routable(idea: Idea) -> bool:
    """Whether the prose names a lane, serving or general LLM work, or the source already chose it a harness or workflow; a listing's other entries are noise."""
    from harness import lanes
    return bool(idea.proposal) or bool(lanes.technique_route(idea.title, idea.summary))


def read_source(conn, src: IdeaSource, known: Known, ideas: list, now: float) -> Tally:
    """Record each idea of one listing that is new; a repeat by name adds its sighting, a repeat by URL or title is skipped."""
    from harness import cuts
    from harness import memory_store as ms
    dropped = getattr(ideas, "dropped", 0)
    proposal = src.query.proposes if src.query is not None and src.query.proposes != "technique" else ""
    tally = Tally(src.name, read=len(ideas) + dropped, filtered=dropped,
                  proposal=proposal or {"harness-releases": HARNESS, "changelog": WORKFLOW}.get(src.kind, ""))
    fresh = []
    for idea in ideas:
        seen = seen_of(idea, src.name)
        by_name = seen.name in known.names
        if by_name or Known._url(idea.url) in known.urls or normal_title(idea.title) in known.titles:
            tally.duplicate += 1
            if by_name:
                ms.record(conn, seen, at=now)
            continue
        if not routable(idea):
            tally.skipped += 1
            continue
        fresh.append(seen)
        known.add(seen.name, seen.url, idea.title)
    for seen in cuts.take(fresh, MAX_NEW, "idea_sources_max_new", f"{src.name}: new ideas left for the next read"):
        ms.record(conn, seen, at=now)
        tally.new += 1
        tally.routed += 1 if seen.lane else 0
        tally.seen.append(seen)
    return tally


def sweep(conn, listings=None, fetch=None, cache_dir: Path | None = None, pacer: Pacer | None = None,
          now: float | None = None, gh=None) -> list[Tally]:
    """Read every idea source once; a failed or rate-limited source is its row and its tally, never the sweep's. The GitHub searches share `gh`, one budgeted client."""
    from harness import feeds, gh_search, github, idea_yield
    from harness import memory_store as ms
    from harness import paths
    now = time.time() if now is None else float(now)
    known = Known(conn)
    out = []
    try:
        listings = sources() if listings is None else listings
    except ValueError as exc:
        out.append(Tally("gh-search-config", error=str(exc)[:200]))
        listings = sources(searches=())
    if gh is None and any(s.kind == "search" for s in listings):
        gh = gh_search.client(Path(cache_dir or (paths.home() / "cache" / "ideas")) / "github", pacer or PACER)
    halted = ""
    retired = idea_yield.settle(conn, listings, now)
    yields = idea_yield.measure(conn, now)
    for src in listings:
        shown = idea_yield.line(yields.get(src.name))
        if src.name in retired:
            out.append(Tally(src.name, retired=retired[src.name], yielded=shown))
            continue
        spent = gh.spent if gh is not None else 0
        try:
            if src.kind == "search":
                if halted:
                    raise feeds.RateLimitedFeed(halted)
                ideas = gh_search.read(src.query, gh, now)
            else:
                ideas = read_listing(src, fetch=fetch, cache_dir=cache_dir, pacer=pacer, now=now)
        except Exception as exc:  # noqa: BLE001 - one source's failure is its row
            limited = isinstance(exc, feeds.RateLimitedFeed) or (src.kind == "search" and gh_search.limited(exc))
            if src.kind == "search" and limited and not halted and not isinstance(exc, github.BudgetError):
                halted = f"an earlier search was refused: {str(exc)[:120]}"
            ms.record_source(conn, src.name, kind=KIND, url=src.url, ok=False, error=str(exc)[:300], at=now, deferred=limited)
            out.append(Tally(src.name, error=str(exc)[:200], deferred=limited, yielded=shown,
                             requests=(gh.spent - spent) if gh is not None else 0))
            continue
        got = read_source(conn, src, known, ideas, now)
        got.yielded = shown
        got.requests = (gh.spent - spent) if gh is not None else 0
        out.append(got)
        ms.record_source(conn, src.name, kind=KIND, url=src.url, at=now)
    return out


def line(t: Tally) -> str:
    """The source's line of the discovery report."""
    if t.retired:
        return f"  {t.source}: retired, not read: {t.retired}"
    if t.error:
        return f"  {t.source}: {'deferred' if t.deferred else 'failed'}: {t.error}"
    return (f"  {t.source}: {t.read} read, {t.new} new, {t.duplicate} duplicate, {t.routed} routed to a lane"
            + (f", {t.skipped} without a lane or topic" if t.skipped else "")
            + (f", {t.filtered} filtered by stars, age or licence" if t.filtered else "")
            + (f", {t.requests} request(s)" if t.requests else "")
            + (f" ({t.proposal} proposals)" if t.proposal else ""))
