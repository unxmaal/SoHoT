"""GitHub repository searches for agent harnesses, coding tools and runtimes as budgeted, filtered idea listings (#2510)."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

DECLARATIONS = Path(__file__).with_name("idea_searches.yaml")
#: A file of this name in the home replaces the shipped queries whole.
OVERRIDE_FILE = "idea-searches.yaml"
SEARCH_API = "https://api.github.com/search/repositories?q={q}&sort=updated&order=desc&per_page=20"
#: What a query proposes: a harness, a tool or runtime, or a method read as a technique.
PROPOSES = ("harness", "tool", "technique")
#: Search requests one sweep sends; cached answers are free and do not count.
BUDGET = 8
_NAME = re.compile(r"[a-z][a-z0-9-]*")


@dataclass(frozen=True)
class Query:
    name: str
    q: str
    proposes: str
    min_stars: int
    max_age_days: int
    #: Lower-case SPDX ids a repo may carry; a repo with none, or NOASSERTION, never passes.
    licenses: tuple = ()

    @property
    def source(self) -> str:
        return f"{self.proposes}-search-{self.name}"

    @property
    def url(self) -> str:
        q = f"{self.q} stars:>={self.min_stars}"
        return SEARCH_API.format(q=quote(q.replace(" ", "+"), safe=":+<>="))


class Listing(list):
    """The ideas a search kept, and how many of the repos it read were dropped, by reason."""

    def __init__(self):
        super().__init__()
        self.dropped = 0
        self.why: dict = {}


def _query(row: dict, default_licenses: tuple, where: str) -> Query:
    if not isinstance(row, dict):
        raise ValueError(f"{where}: a query is a mapping")
    name, q = str(row.get("name") or ""), str(row.get("q") or "").strip()
    if not _NAME.fullmatch(name):
        raise ValueError(f"{where}: name {name!r} must be lower-case words joined by hyphens")
    if not q:
        raise ValueError(f"{where}: {name} names no q")
    proposes = str(row.get("proposes") or "")
    if proposes not in PROPOSES:
        raise ValueError(f"{where}: {name} proposes {proposes!r}, not one of {', '.join(PROPOSES)}")
    out = {}
    for key, floor in (("min_stars", 0), ("max_age_days", 1)):
        value = row.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < floor:
            raise ValueError(f"{where}: {name} {key} must be a whole number of at least {floor}")
        out[key] = value
    licenses = row.get("licenses")
    if licenses is not None and (not isinstance(licenses, list) or not all(isinstance(x, str) for x in licenses)):
        raise ValueError(f"{where}: {name} licenses must be a list of SPDX ids")
    return Query(name, q, proposes, licenses=default_licenses if licenses is None else tuple(x.lower() for x in licenses), **out)


def load(path: Path | None = None) -> list[Query]:
    """The configured queries: the home's override when it exists, else the shipped list; a bad file raises ValueError naming the line."""
    import yaml
    from harness import paths
    path = Path(path) if path else (paths.home() / OVERRIDE_FILE if (paths.home() / OVERRIDE_FILE).exists() else DECLARATIONS)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"{path.name}: not YAML: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("queries", []), list):
        raise ValueError(f"{path.name}: expected a mapping with a queries list")
    licenses = data.get("licenses") or []
    if not isinstance(licenses, list) or not all(isinstance(x, str) for x in licenses):
        raise ValueError(f"{path.name}: licenses must be a list of SPDX ids")
    default = tuple(x.lower() for x in licenses)
    queries = [_query(r, default, f"{path.name} query {i}") for i, r in enumerate(data.get("queries") or [], 1)]
    seen = [q.source for q in queries]
    if len(set(seen)) != len(seen):
        raise ValueError(f"{path.name}: a query name is used twice")
    return queries


def _age_days(stamp, now: float) -> float | None:
    try:
        return (now - datetime.fromisoformat(str(stamp)).astimezone(timezone.utc).timestamp()) / 86400.0
    except ValueError:
        return None


def verdict(repo: dict, query: Query, now: float) -> str:
    """Why a searched repo is dropped, or "" when it stays: a fork or archived repo, too few stars, too old a push, or a licence off the list."""
    if repo.get("fork"):
        return "fork"
    if repo.get("archived"):
        return "archived"
    if int(repo.get("stargazers_count") or 0) < query.min_stars:
        return "stars"
    age = _age_days(repo.get("pushed_at"), now)
    if age is None or age > query.max_age_days:
        return "age"
    spdx = str((repo.get("license") or {}).get("spdx_id") or "").lower()
    if query.licenses and spdx not in query.licenses:
        return "license"
    return ""


def _gh(path: str) -> str:
    """One `gh api` call, through the login gh already holds. Refused in tests."""
    from harness import github
    return github._gh(path)


def client(cache: Path, pacer, budget: int | None = None):
    """The one github.Client of a sweep: its answers cached for a listing's lifetime, each request paced, the budget refused rather than exceeded."""
    from harness import github, idea_sources

    def runner(path: str) -> str:
        pacer.wait(SEARCH_API)
        return _gh(path)
    return github.Client(cache=Path(cache), ttl_hours=idea_sources.CACHE_TTL_S / 3600.0, runner=runner,
                         budget=BUDGET if budget is None else budget, budget_knob="harness/gh_search.py:BUDGET")


def limited(exc: Exception) -> bool:
    """Whether a failed search says GitHub is rate limiting this login, or the sweep's own budget is spent."""
    from harness import feeds, github
    text = str(exc).lower()
    return isinstance(exc, (feeds.RateLimitedFeed, github.BudgetError)) or "rate limit" in text or "http 403" in text or "http 429" in text


def parse(data, query: Query, now: float) -> Listing:
    """A search answer as ideas: each repo that passes `verdict`, proposed as the query says; an error body is no listing."""
    from harness import feeds, idea_sources
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise feeds.FeedError(f"not a search result: {str(data)[:120]}")
    out = Listing()
    for r in items:
        if not isinstance(r, dict) or not r.get("full_name") or not r.get("html_url"):
            continue
        why = verdict(r, query, now)
        if why:
            out.dropped += 1
            out.why[why] = out.why.get(why, 0) + 1
            continue
        repo = r["full_name"].lower()
        about = " ".join(str(r.get("description") or "").split())
        topics = " ".join(r.get("topics") or [])
        title = f"{r['full_name']}: {about}" if about else r["full_name"]
        summary = f"{about} Topics: {topics}".strip()
        if query.proposes == "technique":
            out.append(idea_sources.Idea(title=title, url=r["html_url"], summary=summary))
        else:
            out.append(idea_sources.Idea(title=title, url=r["html_url"], summary=summary, proposal=query.proposes,
                                         name=f"{query.proposes}:{repo}"))
    return out


def read(query: Query, gh, now: float | None = None) -> Listing:
    """One query's repos: a cached answer, else one request of the sweep's budget."""
    path = query.url.removeprefix("https://api.github.com/")
    return parse(gh.get(path), query, time.time() if now is None else float(now))
