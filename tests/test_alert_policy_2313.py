"""Two more outages for the alert policy: a passing main commit no release serves, and the MCP server not answering. #2313."""
from __future__ import annotations

import json
import threading
import urllib.error

import pytest

from harness import alert_policy as ap
from harness import deploy, monitor, needs_you, status_probe
from tests.test_alert_policy_2310 import T, _due, _fire, _said
from tests.test_deploy_1506 import _commit, _git, posix, world  # noqa: F401
from tests.test_monitor_1485 import _env_file, hook, live  # noqa: F401


@posix
def test_the_unserved_mark_is_main_ahead_of_every_release_from_when_main_moved(world, monkeypatch):  # noqa: F811
    link = world["link"]
    monkeypatch.setattr(deploy, "serves", lambda conn, sha, link=None: sha == world["first"])
    deploy._git(link, "fetch", "-q", "origin", "main")
    assert deploy.unserved_mark(None, src=link) is None
    sha = _commit(world["work"], {"f": "two\n"}, "two")
    deploy._git(link, "fetch", "-q", "origin", "main")
    got = deploy.unserved_mark(None, src=link)
    assert got == {"sha": sha, "since": float(deploy._git(link, "show", "-s", "--format=%ct", sha))}
    deploy._tip_mark_set(sha, "local-gate pending", T)
    assert deploy.unserved_mark(None, src=link) is None
    deploy._tip_red().unlink()
    deploy.pause()
    assert deploy.unserved_mark(None, src=link) is None
    deploy.resume()
    monkeypatch.setattr(deploy, "serves", lambda conn, sha, link=None: True)
    assert deploy.unserved_mark(None, src=link) is None
    assert deploy.unserved_mark(None, src=link.parent / "nowhere") is None


def test_the_needs_you_band_names_an_unserved_tip_only_once_it_has_waited_the_hold(tmp_path):
    from tests.test_needs_you_2134 import gather
    r = gather(tmp_path)
    for waited, shown in ((ap.HOLD_S - 1, False), (ap.HOLD_S, True)):
        r["stops"]["unserved"] = {"mark": {"sha": "6a400ae0" + "0" * 32, "since": r["generated"] - waited}}
        got = [c for c in needs_you.conditions(r) if c["key"] == "deploy-not-serving"]
        assert bool(got) is shown
    assert got[0]["alert"] and got[0]["since"] == r["generated"] - ap.HOLD_S and "6a400ae00000" in got[0]["why"]
    assert ap.outage("needs-you", needs_you.SERVICE + got[0]["key"]) == "deploys"
    r["stops"]["unserved"] = {"mark": None}
    assert not [c for c in needs_you.conditions(r) if c["key"] == "deploy-not-serving"]


def test_the_status_page_reads_the_unserved_tip_and_a_down_store_reads_none():
    assert needs_you.read_unserved(None)["mark"] is None and "store down" in needs_you.read_unserved(None)["why"]


class _Got:
    def __init__(self, body: str, status: int = 200):
        self.status, self._body = status, body.encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self._body


def test_the_mcp_probe_sends_an_initialize_and_says_what_failed():
    seen = []
    ok = _Got('event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"serverInfo":{"name":"localharness"}}}\n')

    def opener(req, timeout):
        seen.append((req.full_url, req.get_method(), json.loads(req.data)["method"], timeout))
        return ok
    assert status_probe.mcp_probe(opener=opener) == ""
    assert seen == [("http://127.0.0.1:8899/mcp", "POST", "initialize", status_probe.STATUS_PROBE_S)]

    def slow(req, timeout):
        raise TimeoutError("timed out")
    assert "did not answer an initialize within 20 s" in status_probe.mcp_probe(opener=slow)

    def refused(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 500, "boom", {}, None)
    assert status_probe.mcp_probe(opener=refused) == "the MCP server answered HTTP 500"
    assert status_probe.mcp_probe(opener=lambda req, timeout: _Got("", 503)) == "the MCP server answered HTTP 503"
    assert "without a result" in status_probe.mcp_probe(opener=lambda req, timeout: _Got('{"error":"no"}'))
    assert status_probe.mcp_url({"MCP_PORT": "9001"}) == "http://127.0.0.1:9001/mcp"


def test_monit_checks_the_mcp_server_on_the_same_cycles_as_the_status_page(tmp_path):
    from tests.test_monitor_1485 import _spec
    text = monitor.render(_spec(tmp_path))
    block = text[text.index("check program mcp_server"):].split("\n\n")[0]
    assert "monit-mcp.sh" in block and "then exec" in block and "monit-alert.sh service" in block
    assert f"for {monitor.cycles(monitor.SERVICE_DOWN_S)} cycles" in block
    assert ap.outage("service", "mcp_server") == "MCP server"


def _hist(*items):
    return [{"sha": s, "at": float(t)} for s, t in items]


def test_the_not_serving_replay_opens_at_the_first_commit_no_release_holds_and_closes_when_one_does():
    commits = _hist(("a" * 40, 100), ("b" * 40, 5000), ("c" * 40, 20000))
    deploys = [{"id": 7, "sha": "z" * 40, "at": 50.0}, {"id": 8, "sha": "b" * 40, "at": 9000.0}]
    got = ap.unserved_events(commits, deploys, 0.0)
    assert [(e["at"], e["kind"]) for e in got] == [(100.0, "needs-you"), (5000.0, "needs-you"), (9000.0, "recovered"), (20000.0, "needs-you")]
    assert "release 7 still serving" in got[0]["description"] and got[0]["service"] == "needs-you/deploy-not-serving"
    done = ap.replay(got, 0.0, 40000.0, step=300.0)
    said = [t for _, t in done["posts"]]
    assert [p.split(":")[0] for p in said] == ["SoHoT is not working", "SoHoT is working again", "SoHoT is not working"]
    assert "aaaaaaaaaaaa merged" in said[0] and done["open"] == {"needs-you/deploy-not-serving": "deploys"}
    early = ap.replay(got, 0.0, ap.HOLD_S - 700, step=300.0)
    assert early["posts"] == [] and early["still_held"]


def test_the_not_serving_replay_carries_a_stretch_open_at_its_start_and_drops_one_closed_before_it():
    commits = _hist(("a" * 40, 100), ("b" * 40, 200))
    assert ap.unserved_events(commits, [{"id": 1, "sha": "b" * 40, "at": 300.0}], 1000.0) == []
    got = ap.unserved_events(commits, [], 1000.0)
    assert [(e["at"], e["kind"]) for e in got] == [(1000.0, "needs-you")] and got[0]["description"].startswith("bbbbbbbbbbbb")


def _three_merges(world, monkeypatch, gap=1800):  # noqa: F811
    """Main moves three times, `gap` apart, while the release link keeps serving the first commit."""
    link = world["link"]
    _git(link, "pull", "-q", "origin", "main")
    monkeypatch.setattr(deploy, "serves", lambda conn, sha, link=None: sha == world["first"])
    shas = []
    for i in range(3):
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"{int(T) + i * gap} +0000")
        shas.append(_commit(world["work"], {"f": f"{i}\n"}, f"merge {i}"))
    deploy._git(link, "fetch", "-q", "origin", "main")
    return link, shas


@posix
def test_three_merges_half_an_hour_apart_that_never_deploy_alert_an_hour_after_the_first(world, monkeypatch, hook, live, tmp_path):  # noqa: F811
    from tests.test_needs_you_2134 import gather
    _env_file(hook)
    link, shas = _three_merges(world, monkeypatch)
    got = deploy.unserved_mark(None, src=link)
    assert got == {"sha": shas[-1], "since": T}
    r = gather(tmp_path, now=T)
    r["stops"]["unserved"] = {"mark": got}
    shown = []
    for now in (T + 1800, T + ap.HOLD_S - 1, T + ap.HOLD_S):
        r["generated"] = now
        shown.append([c for c in needs_you.conditions(r) if c["key"] == "deploy-not-serving"])
    assert [bool(x) for x in shown] == [False, False, True] and shown[-1][0]["since"] == T
    sent = []
    needs_you.sync(r, send=lambda kind, env, home=None: sent.append(env))
    assert sent[0]["MONIT_SINCE"] == str(T)
    monitor.alert("needs-you", {k: v for k, v in sent[0].items()}, clock=lambda: T + ap.HOLD_S, measure=lambda: [])
    assert _said() == []
    assert len(_due(T + ap.HOLD_S)) == 1 and f"{shas[-1][:12]}" in _said()[0] and "for 1h" in _said()[0]


@posix
def test_a_tip_that_passed_after_a_long_red_run_starts_the_not_serving_clock_when_it_passed(world, monkeypatch):  # noqa: F811
    link, shas = _three_merges(world, monkeypatch)
    deploy._tip_mark_set(shas[-1], "gate red", T + 100)
    deploy._tip_clear(T + 4000)
    assert deploy.unserved_mark(None, src=link)["since"] == T + 4000
    deploy._tip_cleared().unlink()
    assert deploy.unserved_mark(None, src=link)["since"] == T


@posix
def test_each_passing_poll_of_a_main_that_keeps_merging_leaves_the_not_serving_clock_at_the_oldest_unserved_commit(world, monkeypatch):  # noqa: F811
    link, shas = _three_merges(world, monkeypatch)
    for now in (T + 1900, T + 3700, T + 5500):
        deploy._tip_clear(now)
        assert not deploy._tip_cleared().exists()
        assert deploy.unserved_mark(None, src=link)["since"] == T
    deploy._tip_mark_set(shas[-1], "gate red", T + 6000)
    deploy._tip_clear(T + 6100)
    assert float(deploy._tip_cleared().read_text(encoding="utf-8")) == T + 6100
    assert not deploy._tip_red().exists()


def test_an_unreadable_tip_mark_is_an_error_not_no_mark_and_the_next_refusal_replaces_it(tmp_path):
    assert deploy.tip_mark() is None
    deploy._tip_red().write_text("{not json", encoding="utf-8")
    with pytest.raises(deploy.DeployError, match="unreadable"):
        deploy.tip_mark()
    deploy._tip_mark_set("a" * 40, "gate red", T)
    assert deploy.tip_mark() == {"sha": "a" * 40, "why": "gate red", "since": T}


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/alert_policy.py:save")
@pytest.mark.parametrize("which", ["alert", "govern"])
def test_two_passes_of_the_policy_at_once_keep_each_others_entries(which, hook, live):
    _env_file(hook)
    held, release, done = threading.Event(), threading.Event(), threading.Event()

    def other_pass():
        with ap.locked():
            state = ap.load()
            held.set()
            release.wait(10)
            ap.begin(state, {"at": T, "kind": "queue-stale", "service": "queue_moves", "description": "idle"})
            ap.save(state)

    def second_pass():
        if which == "alert":
            _fire("deploy", "deploy", "deploy 6a400ae0 failed", T)
        else:
            monitor.govern([], T + 10, complete=False)
        done.set()

    first, second = threading.Thread(target=other_pass), threading.Thread(target=second_pass)
    first.start()
    assert held.wait(10)
    second.start()
    assert not done.wait(0.5)
    release.set()
    first.join(10)
    second.join(10)
    assert set(ap.load()[ap.OPEN]) == {"queue_moves", "deploy"} - ({"deploy"} if which == "govern" else set())
