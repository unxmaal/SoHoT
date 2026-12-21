"""Reddit read over OAuth: client-credentials token, authenticated JSON listings parsed into feed entries (#2247)."""
from __future__ import annotations

import base64
import json
import logging
import os
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from harness import feeds, paths

log = logging.getLogger(__name__)

API_BASE = "https://oauth.reddit.com"
TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
#: Names the app, never a person.
USER_AGENT = "macos:sohot-discovery:v1 (script app reading public listings to propose models)"
FILE_NAME = "reddit.json"
KEYCHAIN_SERVICE = "sohot-reddit"
#: "file" skips the keychain, so a test or a headless host never asks it.
STORE_ENV = "SOHOT_REDDIT_STORE"
MIN_GAP_S = 1.0
TOKEN_SLACK_S = 60.0
_REDDIT = "https://www.reddit.com"

class _Session:
    token, expires, last = "", 0.0, 0.0


_state = _Session()


class NoCredentials(feeds.FeedError):
    """No usable reddit client id and secret; the message says what is wrong, never what the file holds."""


def reset() -> None:
    _state.token, _state.expires, _state.last = "", 0.0, 0.0


def secrets_path() -> Path:
    return paths.home() / "secrets" / FILE_NAME


def setup_steps() -> str:
    return ("register a \"script\" app at reddit.com/prefs/apps, then write "
            "{\"client_id\": \"<id under the app name>\", \"client_secret\": \"<secret>\"} to "
            f"$LOCALHARNESS_HOME/secrets/{FILE_NAME} with chmod 600 (or store that JSON in the macOS keychain, "
            f"service {KEYCHAIN_SERVICE})")


def is_reddit(source) -> bool:
    """A source read through the OAuth API."""
    return urllib.parse.urlsplit(getattr(source, "url", "") or "").hostname == "oauth.reddit.com"


def is_post(url: str) -> bool:
    return urllib.parse.urlsplit(url or "").hostname in ("www.reddit.com", "reddit.com")


def _pair(raw: str, where: str) -> tuple[str, str]:
    try:
        d = json.loads(raw)
    except ValueError:
        raise NoCredentials(f"{where} is not JSON") from None
    cid, secret = (d.get("client_id"), d.get("client_secret")) if isinstance(d, dict) else (None, None)
    if not (isinstance(cid, str) and cid.strip() and isinstance(secret, str) and secret.strip()):
        raise NoCredentials(f"{where} needs a non-empty client_id and client_secret")
    return cid.strip(), secret.strip()


def _from_file(path: Path) -> tuple[str, str]:
    st = os.stat(path)
    if st.st_mode & 0o077:
        raise NoCredentials(f"{path} is mode {st.st_mode & 0o777:03o}, readable by others; refused until `chmod 600`")
    geteuid = getattr(os, "geteuid", None)
    if geteuid and st.st_uid != geteuid():
        raise NoCredentials(f"{path} belongs to another user; refused")
    return _pair(path.read_text(encoding="utf-8"), str(path))


def _from_keychain(run) -> tuple[str, str] | None:
    r = run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"], capture_output=True, text=True)
    if r.returncode != 0 or not (r.stdout or "").strip():
        return None
    return _pair(r.stdout.strip(), f"keychain item {KEYCHAIN_SERVICE}")


def credentials(run=None) -> tuple[str, str]:
    """(client_id, client_secret) from the 0600 file, else the macOS keychain; NoCredentials says what to fix."""
    if run is None:
        run = subprocess.run
    path = secrets_path()
    if path.exists():
        return _from_file(path)
    if sys.platform == "darwin" and os.environ.get(STORE_ENV) != "file":
        got = _from_keychain(run)
        if got:
            return got
    raise NoCredentials(f"no reddit credentials: {setup_steps()}")


def missing(run=None) -> str:
    """Why the reddit sources are off, or "" once credentials are usable."""
    if run is None:
        run = subprocess.run
    try:
        credentials(run)
    except NoCredentials as exc:
        return str(exc)
    return ""


def failed_unauthenticated(name: str, error: str) -> bool:
    """A reddit source whose recorded failure is a read of the old unauthenticated URL, which no longer happens."""
    return name in {s.name for s in feeds.DEFAULT_SOURCES if is_reddit(s)} and f"{_REDDIT}/" in (error or "")


def _wait(sleep, now) -> None:
    gap = MIN_GAP_S - (now() - _state.last)
    if gap > 0:
        sleep(gap)
    _state.last = now()


def _fetch(*a, **k) -> str:
    return feeds.fetch(*a, **k)


def token(force: bool = False, fetcher=None, sleep=time.sleep, now=time.time) -> str:
    """The bearer token, fetched with client credentials and kept until shortly before it ends."""
    if not force and _state.token and now() < _state.expires:
        return _state.token
    fetcher = fetcher or _fetch
    cid, secret = credentials()
    basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    _wait(sleep, now)
    text = fetcher(TOKEN_URL, data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
                   headers={"Authorization": f"Basic {basic}", "User-Agent": USER_AGENT,
                            "Content-Type": "application/x-www-form-urlencoded"})
    try:
        got = json.loads(text)
        tok = got["access_token"]
        ttl = float(got.get("expires_in", 3600))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise feeds.FeedError("reddit token reply had no access_token") from None
    if not isinstance(tok, str) or not tok:
        raise feeds.FeedError("reddit token reply had no access_token")
    _state.token, _state.expires = tok, now() + max(TOKEN_SLACK_S, ttl - TOKEN_SLACK_S)
    log.info("reddit token fetched, good for %.0f s", ttl)
    return tok


def get(url: str, fetcher=None, sleep=time.sleep, now=time.time) -> str:
    """The JSON at `url` on the OAuth host; one new token and one retry when reddit answers 401."""
    parts = urllib.parse.urlsplit(url)
    target = API_BASE + parts.path + (f"?{parts.query}" if parts.query else "")
    fetcher = fetcher or _fetch
    for attempt in (0, 1):
        tok = token(force=attempt == 1, fetcher=fetcher, sleep=sleep, now=now)
        _wait(sleep, now)
        try:
            return fetcher(target, headers={"Authorization": f"Bearer {tok}", "User-Agent": USER_AGENT})
        except feeds.FeedError as exc:
            if exc.status != 401 or attempt == 1:
                raise
            log.info("reddit answered 401, fetching a new token")
            _state.token, _state.expires = "", 0.0
    raise AssertionError("unreachable")


def _day(created) -> str:
    try:
        return datetime.fromtimestamp(float(created), timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _kids(node) -> list[dict]:
    try:
        return [k["data"] for k in node["data"]["children"] if isinstance(k, dict) and isinstance(k.get("data"), dict)]
    except (KeyError, TypeError):
        raise feeds.FeedError("not a reddit listing") from None


def _load(text: str):
    try:
        return json.loads(text)
    except ValueError:
        raise feeds.FeedError("not a reddit listing: not JSON") from None


def parse_listing(text: str) -> list[feeds.Entry]:
    """One entry per post: title, permalink, day, and the post text followed by the page it links to."""
    out = []
    for d in _kids(_load(text)):
        if "title" not in d:
            continue
        url = d.get("url") or ""
        outbound = "" if d.get("is_self") or is_post(url) or "redd.it" in url else url
        out.append(feeds.Entry(title=str(d["title"]), link=_REDDIT + str(d.get("permalink") or ""),
                               updated=_day(d.get("created_utc")),
                               body=f"{d.get('selftext') or ''}\n{outbound}".strip()))
    return out


def _walk(kids: list[dict], title: str, out: list) -> None:
    for d in kids:
        if "body" in d:
            out.append(feeds.Entry(title=f"/u/{d.get('author') or '[deleted]'} on {title}",
                                   link=_REDDIT + str(d.get("permalink") or ""),
                                   updated=_day(d.get("created_utc")), body=str(d["body"])))
        if isinstance(d.get("replies"), dict):
            _walk(_kids(d["replies"]), title, out)


def parse_comments(text: str) -> list[feeds.Entry]:
    """Every comment under a post, replies included, titled the way the Atom reader titled them."""
    doc = _load(text)
    if not (isinstance(doc, list) and len(doc) == 2):
        raise feeds.FeedError("not a reddit comment page")
    posts = _kids(doc[0])
    out: list[feeds.Entry] = []
    _walk(_kids(doc[1]), str(posts[0].get("title") or "") if posts else "", out)
    return out


def comments(permalink: str, fetcher=None) -> list[feeds.Entry]:
    path = urllib.parse.urlsplit(permalink).path.rstrip("/")
    return parse_comments((fetcher or get)(f"{API_BASE}{path}?raw_json=1&limit=100"))
