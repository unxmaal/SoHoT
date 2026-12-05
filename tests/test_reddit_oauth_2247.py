"""The three reddit feeds are read over OAuth against a fake reddit, and stay off without credentials. #2247."""
from __future__ import annotations

import base64
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

import pytest

from harness import feeds, loopback, needs_you, paths, reddit
from harness import status_page as sp
from tests.test_status_view_2078 import _gather

CID, SECRET = "client-id-abc", "client-secret-SHH-9f3"
NAMES = ("reddit-sd-week", "reddit-sd-recap", "reddit-localllama-week")

LISTING = {"data": {"children": [
    {"kind": "t3", "data": {"title": "Flux LoRA cut render time 5x", "permalink": "/r/StableDiffusion/comments/aaa/flux/",
                            "created_utc": 1764547200, "is_self": False, "url": "https://huggingface.co/acme/fast-flux",
                            "selftext": ""}},
    {"kind": "t3", "data": {"title": "Local AI News You Missed", "permalink": "/r/StableDiffusion/comments/bbb/recap/",
                            "created_utc": 1764547200, "is_self": True, "url": "https://www.reddit.com/r/x/comments/bbb/",
                            "selftext": "Try https://github.com/acme/turbo-tts today"}},
]}}
COMMENTS = [{"data": {"children": [{"kind": "t3", "data": {"title": "Flux post"}}]}},
            {"data": {"children": [{"kind": "t1", "data": {
                "author": "alice", "body": "use https://huggingface.co/acme/fast-flux", "permalink": "/r/x/comments/aaa/f/c1/",
                "created_utc": 1764547200,
                "replies": {"data": {"children": [{"kind": "t1", "data": {
                    "author": "bob", "body": "agreed", "permalink": "/r/x/comments/aaa/f/c2/", "replies": ""}}]}}}}]}}]


class FakeReddit:
    def __init__(self):
        self.tokens, self.hits, self.agents, self.seen_auth = 0, [], set(), []
        self.reject_next, self.token_status, self.limit_remaining = 0, 200, None
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                outer.agents.add(self.headers.get("User-Agent"))
                n = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(n).decode())
                want = "Basic " + base64.b64encode(f"{CID}:{SECRET}".encode()).decode()
                if outer.token_status != 200 or self.headers.get("Authorization") != want \
                        or form.get("grant_type") != ["client_credentials"]:
                    return self._send(outer.token_status if outer.token_status != 200 else 401, {"error": 401})
                outer.tokens += 1
                self._send(200, {"access_token": f"tok-{outer.tokens}-SECRETTOKEN", "expires_in": 3600, "token_type": "bearer"})

            def do_GET(self):
                outer.agents.add(self.headers.get("User-Agent"))
                auth = self.headers.get("Authorization")
                outer.seen_auth.append(auth)
                outer.hits.append(self.path)
                if outer.reject_next:
                    outer.reject_next -= 1
                    return self._send(401, {"error": 401})
                if auth != f"Bearer tok-{outer.tokens}-SECRETTOKEN":
                    return self._send(401, {"error": 401})
                self._send(200, COMMENTS if "/comments/" in urlsplit(self.path).path else LISTING)

        self.server = loopback.HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake(monkeypatch):
    f = FakeReddit()
    monkeypatch.setattr(reddit, "API_BASE", f.url)
    monkeypatch.setattr(reddit, "TOKEN_URL", f.url + "/api/v1/access_token")
    monkeypatch.setattr(reddit, "MIN_GAP_S", 0.0)
    monkeypatch.setattr(reddit, "_fetch", feeds.fetch)
    yield f
    f.close()


@pytest.fixture(autouse=True)
def _reddit_line_loud(monkeypatch):
    monkeypatch.setattr(sp, "reddit_off", reddit.missing)


def _write(mode=0o600, body=None):
    p = reddit.secrets_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(body or {"client_id": CID, "client_secret": SECRET}), encoding="utf-8")
    p.chmod(mode)
    return p


def _src(name="reddit-sd-week"):
    return next(s for s in feeds.with_reddit(feeds.DEFAULT_SOURCES) if s.name == name)


def test_token_is_fetched_with_client_credentials_and_a_user_agent_that_names_the_app(fake):
    _write()
    assert reddit.token().startswith("tok-1-")
    assert fake.agents == {reddit.USER_AGENT}
    assert "sohot" in reddit.USER_AGENT and "/u/" not in reddit.USER_AGENT
    reddit.token()
    assert fake.tokens == 1


def test_a_401_fetches_a_new_token_and_retries_once(fake):
    _write()
    reddit.get("https://oauth.reddit.com/r/LocalLLaMA/top?t=week")
    fake.reject_next = 1
    body = reddit.get("https://oauth.reddit.com/r/LocalLLaMA/top?t=week")
    assert json.loads(body) == LISTING
    assert fake.tokens == 2
    assert fake.seen_auth[-1] == "Bearer tok-2-SECRETTOKEN"


def test_a_second_401_is_raised_not_looped(fake):
    _write()
    fake.reject_next = 5
    with pytest.raises(feeds.FeedError) as e:
        reddit.get("https://oauth.reddit.com/r/LocalLLaMA/top?t=week")
    assert e.value.status == 401
    assert fake.tokens == 2


def test_the_listing_becomes_entries_and_proposals(fake, tmp_path):
    _write()
    entries = feeds.read(_src(), cache_dir=tmp_path / "c", store=None)
    assert [e.title for e in entries] == ["Flux LoRA cut render time 5x", "Local AI News You Missed"]
    assert entries[0].link == "https://www.reddit.com/r/StableDiffusion/comments/aaa/flux/"
    assert entries[0].updated == "2025-12-01"
    names = {p.name for p in feeds.candidates(entries, source="reddit-sd-week")}
    assert {"acme/fast-flux", "acme/turbo-tts"} <= names
    assert fake.hits[0].startswith("/r/StableDiffusion/top?t=week")


def test_a_post_s_comments_are_read_over_oauth_with_replies(fake):
    _write()
    got = feeds.comments("https://www.reddit.com/r/x/comments/aaa/f/")
    assert [e.title for e in got] == ["/u/alice on Flux post", "/u/bob on Flux post"]
    assert fake.hits[-1].startswith("/r/x/comments/aaa/f?raw_json=1")


def test_absent_credentials_keep_the_sources_off_and_needs_you_says_what_to_set_up(tmp_path):
    for n in NAMES:
        assert not _src(n).enabled
    assert not any(s.enabled for s in feeds.load_sources() if s.name in NAMES)
    r = _gather(tmp_path)
    got = {c["key"]: c for c in needs_you.conditions(r)}
    line = got["reddit-credentials"]["line"]
    assert "reddit.com/prefs/apps" in line and "secrets/reddit.json" in line and "chmod 600" in line


def test_credentials_switch_the_sources_on_and_the_needs_you_line_goes(tmp_path):
    _write()
    assert all(_src(n).enabled for n in NAMES)
    assert all(s.enabled for s in feeds.load_sources() if s.name in NAMES)
    assert "reddit-credentials" not in {c["key"] for c in needs_you.conditions(_gather(tmp_path))}


def test_a_saved_config_cannot_pin_the_dead_urls(tmp_path):
    old = feeds.Source("reddit-sd-week", "https://www.reddit.com/r/StableDiffusion/top/.rss?t=week", enabled=False)
    cfg = tmp_path / "sources.json"
    feeds.save_sources([old], cfg)
    _write()
    (got,) = feeds.load_sources(cfg)
    assert got.enabled and got.url.startswith("https://oauth.reddit.com/")


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o666])
def test_a_secrets_file_looser_than_600_is_refused(mode):
    _write(mode)
    with pytest.raises(reddit.NoCredentials) as e:
        reddit.credentials()
    assert "chmod 600" in str(e.value) and SECRET not in str(e.value)
    assert reddit.missing() and not _src().enabled


@pytest.mark.parametrize("body", [{"client_id": CID}, {"client_id": "", "client_secret": ""}, ["x"]])
def test_a_secrets_file_without_both_halves_is_refused(body):
    _write(body=body)
    assert reddit.missing() and not _src().enabled


def test_the_keychain_is_read_on_a_mac_when_there_is_no_file(monkeypatch):
    monkeypatch.delenv(reddit.STORE_ENV)
    monkeypatch.setattr(reddit.sys, "platform", "darwin")
    calls = []

    class R:
        returncode, stdout = 0, json.dumps({"client_id": CID, "client_secret": SECRET})

    def run(cmd, **kw):
        calls.append(cmd)
        return R

    assert reddit.credentials(run) == (CID, SECRET)
    assert calls[0][:3] == ["security", "find-generic-password", "-s"]
    monkeypatch.setattr(reddit.sys, "platform", "linux")
    with pytest.raises(reddit.NoCredentials):
        reddit.credentials(run)


def test_an_old_unauthenticated_failure_does_not_name_a_working_source_dead(fake, tmp_path):
    _write()
    for _ in range(feeds.DEAD_AFTER + 2):
        feeds.record_failure("reddit-sd-week", "https://www.reddit.com/r/StableDiffusion/top/.rss?t=week: HTTP 404")
    assert feeds.dead() == []
    for _ in range(feeds.DEAD_AFTER):
        feeds.record_failure("reddit-sd-week", f"{fake.url}/r/StableDiffusion/top: HTTP 403")
    assert [r["name"] for r in feeds.dead()] == ["reddit-sd-week"]


def test_no_token_or_secret_reaches_the_log_the_store_or_an_error(fake, tmp_path, caplog, capsys):
    _write()
    caplog.set_level(logging.DEBUG)
    reddit.get("https://oauth.reddit.com/r/LocalLLaMA/top?t=week")
    fake.reject_next = 9
    with pytest.raises(feeds.FeedError) as e:
        feeds.read(_src(), cache_dir=tmp_path / "c")
    fake.token_status = 403
    reddit.reset()
    with pytest.raises(feeds.FeedError) as e2:
        reddit.token()
    row = next(r for r in feeds.staleness() if r["name"] == "reddit-sd-week")
    seen = "\n".join([caplog.text, capsys.readouterr().out, capsys.readouterr().err, str(e.value), str(e2.value),
                      json.dumps(row), json.dumps(_gather(tmp_path), default=str)])
    for secret in (SECRET, "SECRETTOKEN", base64.b64encode(f"{CID}:{SECRET}".encode()).decode()):
        assert secret not in seen
    assert reddit.log.name in caplog.text


def test_the_secrets_path_lives_under_the_home_not_the_repo():
    assert reddit.secrets_path() == paths.home() / "secrets" / "reddit.json"


def test_a_test_without_a_fake_reddit_cannot_reach_the_real_one():
    _write()
    reddit.reset()
    with pytest.raises(RuntimeError, match="a test asked a real registry"):
        reddit.get("https://oauth.reddit.com/r/StableDiffusion/top?t=week")


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/reddit.py:_day:except")
@pytest.mark.parametrize("created", ["yesterday", 1e30, None, {"x": 1}])
def test_a_post_with_an_unreadable_date_is_kept_undated_beside_a_dated_one(created):
    bad = {"kind": "t3", "data": {"title": "odd date", "permalink": "/r/x/comments/ccc/odd/", "created_utc": created}}
    good = LISTING["data"]["children"][0]
    got = reddit.parse_listing(json.dumps({"data": {"children": [bad, good]}}))
    assert [(e.title, e.updated) for e in got] == [("odd date", ""), ("Flux LoRA cut render time 5x", "2025-12-01")]
