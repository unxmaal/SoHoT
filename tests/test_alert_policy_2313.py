"""Two more outages for the alert policy: a passing main commit no release serves, and the MCP server not answering. #2313."""
from __future__ import annotations

import json
import urllib.error

from harness import alert_policy as ap
from harness import deploy, monitor, needs_you, status_probe
from tests.test_alert_policy_2310 import T
from tests.test_deploy_1506 import _commit, posix, world  # noqa: F401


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
