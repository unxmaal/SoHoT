"""More idea sources: arXiv listings and GitHub releases as technique proposals, deduped and counted per source (#2510)."""
from __future__ import annotations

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


def sources() -> list[IdeaSource]:
    return [IdeaSource("arxiv-cs-cl-se", ARXIV_API)] + [
        IdeaSource("release-" + repo.split("/")[1], RELEASES.format(repo=repo), label=repo.split("/")[1]) for repo in RELEASE_REPOS]


@dataclass
class Idea:
    title: str
    url: str
    summary: str = ""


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
    seen: list = field(default_factory=list)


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
    from harness import feeds
    return feeds.fetch(url)


def read_listing(src: IdeaSource, fetch=None, cache_dir: Path | None = None, pacer: Pacer | None = None,
                 now: float | None = None) -> list[Idea]:
    """The source's entries from a cached copy younger than CACHE_TTL_S, else one paced fetch; a page that does not parse is never cached."""
    from harness import paths
    cache_dir = Path(cache_dir or (paths.home() / "cache" / "ideas"))
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / f"{re.sub(r'[^A-Za-z0-9_-]', '_', src.name)}.xml"
    now = time.time() if now is None else float(now)
    if cached.exists() and now - cached.stat().st_mtime < CACHE_TTL_S:
        return _labelled(parse(cached.read_text(encoding="utf-8")), src)
    (pacer or PACER).wait(src.url)
    text = (fetch or _fetch)(src.url)
    ideas = _labelled(parse(text), src)
    cached.write_text(text, encoding="utf-8")
    return ideas


PACER = Pacer()


class Known:
    """What the store already holds as techniques, by name, URL and normalized title."""

    def __init__(self, conn):
        self.names: set = set()
        self.urls: set = set()
        self.titles: set = set()
        for r in conn.execute("SELECT name FROM proposals WHERE category = 'technique'"):
            self.names.add(r["name"])
        for r in conn.execute("SELECT s.url, s.why FROM sightings s JOIN proposals p ON p.id = s.proposal_id "
                              "WHERE p.category = 'technique'"):
            self.urls.add(self._url(r["url"]))
            self.titles.add(normal_title(r["why"]))

    @staticmethod
    def _url(url: str) -> str:
        from harness import technique_triage as tt
        return tt.key_of(url)

    def add(self, name: str, url: str, title: str) -> None:
        self.names.add(name)
        self.urls.add(self._url(url))
        self.titles.add(normal_title(title))


def name_of(url: str) -> str:
    """The proposal an idea is: arxiv:<id> for a paper, release:<repo>@<tag> for a GitHub release, else post:<host and path>."""
    from harness import posts
    m = re.search(r"github\.com/([^/]+/[^/]+)/releases/tag/([^/?#]+)", url)
    return f"release:{m.group(1)}@{m.group(2)}" if m else posts.name_of(url)


def seen_of(idea: Idea, source: str):
    """One idea as a technique sighting in the shape papers.proposal writes."""
    from harness import feeds, papers
    from harness import memory_store as ms
    lane = papers.lane_of(idea.title, idea.summary)
    if len(f"{idea.title}. {idea.summary}") > papers.DESCRIPTION_CHARS:
        from harness import cuts
        cuts.cut("papers_description_chars", f"{name_of(idea.url)}: the entry kept to its head")
    return ms.Seen(name=name_of(idea.url), source=source, url=idea.url, why=idea.title[:160],
                   relevance=feeds.relevance(f"{idea.title} {idea.summary}"), lane=lane,
                   lane_source="prose" if lane else "",
                   description=f"{idea.title}. {idea.summary}"[:papers.DESCRIPTION_CHARS], category=ms.TECHNIQUE)


def routable(idea: Idea) -> bool:
    """Whether the prose names a lane, serving or general LLM work; a listing's other entries are noise."""
    from harness import lanes
    return bool(lanes.technique_route(idea.title, idea.summary))


def read_source(conn, src: IdeaSource, known: Known, ideas: list, now: float) -> Tally:
    """Record each idea of one listing that is new; a repeat by name adds its sighting, a repeat by URL or title is skipped."""
    from harness import cuts
    from harness import memory_store as ms
    tally = Tally(src.name, read=len(ideas))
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
          now: float | None = None) -> list[Tally]:
    """Read every idea source once; a failed or rate-limited source is its row and its tally, never the sweep's."""
    from harness import feeds
    from harness import memory_store as ms
    now = time.time() if now is None else float(now)
    known = Known(conn)
    out = []
    for src in (sources() if listings is None else listings):
        try:
            ideas = read_listing(src, fetch=fetch, cache_dir=cache_dir, pacer=pacer, now=now)
        except Exception as exc:  # noqa: BLE001 - one source's failure is its row
            limited = isinstance(exc, feeds.RateLimitedFeed)
            ms.record_source(conn, src.name, kind=KIND, url=src.url, ok=False, error=str(exc)[:300], at=now, deferred=limited)
            out.append(Tally(src.name, error=str(exc)[:200], deferred=limited))
            continue
        out.append(read_source(conn, src, known, ideas, now))
        ms.record_source(conn, src.name, kind=KIND, url=src.url, at=now)
    return out


def line(t: Tally) -> str:
    """The source's line of the discovery report."""
    if t.error:
        return f"  {t.source}: {'deferred' if t.deferred else 'failed'}: {t.error}"
    return (f"  {t.source}: {t.read} read, {t.new} new, {t.duplicate} duplicate, {t.routed} routed to a lane"
            + (f", {t.skipped} without a lane or topic" if t.skipped else ""))
