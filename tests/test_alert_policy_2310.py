"""Discord hears only of SoHoT not working, held past a knob: one post at the start, reminders, one at the end; the rest is the digest. #2310."""
from __future__ import annotations

import json
import re
import time
import urllib.error

import pytest

from harness import alert_policy as ap
from harness import deploy, heartbeat, monitor, needs_you, status_probe
from tests.test_deploy_1506 import _commit, _green, alerts, posix, world  # noqa: F401
from tests.test_monitor_1485 import _Hook, _env_file, hook, live  # noqa: F401

T = 1_794_500_000.0
HOLD, REMIND = ap.HOLD_S, ap.REMIND_S
#: One alert per way SoHoT stops working: (label, kind, service, description).
OUTAGES = [
    ("deploys", "deploy", "deploy", "deploy 6a400ae0 failed: local gate red"),
    ("deploys", "needs-you", "needs-you/deploy-main-red", "Main's newest commit has no passing local-gate result"),
    ("gateway", "service", "service_gateway", "failed protocol test at [127.0.0.1]:4000"),
    ("gateway", "gateway-degraded", "gateway_served", "the gateway serves the base config"),
    ("queue", "queue-stale", "queue_moves", "nothing has run for 2.0 h with 3 due job(s) pending"),
    ("discovery", "service", "screen", "screen stopped by 3 harness_errors"),
    ("discovery", "needs-you", "needs-you/discovery-stalled", "The discovery loop has stalled"),
    ("fetching", "needs-you", "needs-you/egress-stopped", "Fetching is stopped for the day"),
    ("verdicts unchecked", "needs-you", "needs-you/canary-failing", "the canary's plants missed their expected verdicts: gguf-first"),
    ("status page", "service", "status_page", "the status page did not answer within 20 s"),
    ("deploys", "needs-you", "needs-you/deploy-not-serving", "6a400ae0c1a7 merged 1h 0m ago"),
    ("MCP server", "service", "mcp_server", "the MCP server did not answer an initialize within 20 s"),
    ("store", "store", "store_postgres", "postgres is not accepting connections"),
    ("disk full, work paused", "disk-pause", "system_data", "space free 24.0 GB matches resource limit"),
]
WARNINGS = [("disk", "system_data"), ("memory", "memory_pressure"), ("volume-low", "models_volume"), ("store-backup", "store_backup"),
            ("gpu-refused", "gpu"), ("service", "service_tts"), ("service", "interactive"), ("needs-you", "needs-you/job-failed-12"),
            ("needs-you", "needs-you/check-memory_pressure"), ("needs-you", "needs-you/hold-gpu")]


def _fire(kind, service, desc, at):
    return monitor.alert(kind, {"MONIT_SERVICE": service, "MONIT_DESCRIPTION": desc}, clock=lambda: at, measure=lambda: [],
                         pause=lambda why: {"queue": "paused", "runs": []})


def _due(now, **kw):
    return monitor.govern(monitor.still_open(monitor.alerts(0)), now, **kw)


def _said():
    return [json.loads(b)["content"] for b in _Hook.bodies]


@pytest.mark.parametrize("what,kind,service,desc", OUTAGES, ids=[f"{o[0]}-{o[2]}" for o in OUTAGES])
def test_an_outage_posts_once_after_the_hold_never_before_and_recovers_once(what, kind, service, desc, hook, live):
    _env_file(hook)
    lead = (monitor.cycles(monitor.SERVICE_DOWN_S) - 1) * monitor.CYCLE_S if kind in ("service", "store") else 0
    began = T - lead
    got = _fire(kind, service, desc, T)
    assert got["webhook"].startswith("held: ") and _said() == []
    assert _due(began + HOLD - 1) == [] and _said() == []
    assert len(_due(began + HOLD)) == 1
    assert len(_said()) == 1 and _said()[0].startswith(f"{monitor.TITLE}: SoHoT is not working: {what}, for 1h") and desc[:40] in _said()[0]
    assert _due(began + HOLD + 600) == [] and len(_said()) == 1
    end = _fire(monitor.RECOVERED, service, "back", T + 5400)
    assert len(_said()) == 2 and end["policy"] == "recovery posted"
    assert _said()[1] == f"{monitor.TITLE}: SoHoT is working again: {what}, after {heartbeat.ago(5400 + lead)}"
    _fire(monitor.RECOVERED, service, "back", T + 5500)
    assert _due(T + 9000) == [] and len(_said()) == 2


@pytest.mark.parametrize("kind,service", WARNINGS)
def test_a_warning_never_reaches_discord_however_long_it_lasts(kind, service, hook, live):
    _env_file(hook)
    got = _fire(kind, service, "a warning", T)
    assert got["webhook"].startswith("digest: ")
    _due(T + 3 * 86400, complete=False)
    assert all("SoHoT digest" in s and "not working" not in s for s in _said()) and len(_said()) <= 1


def test_an_outage_that_ends_inside_the_hold_posts_nothing_and_joins_the_digest(hook, live):
    _env_file(hook)
    _fire("queue-stale", "queue_moves", "nothing has run", T)
    end = _fire(monitor.RECOVERED, "queue_moves", "moving", T + 1200)
    assert end["webhook"] == "its start never reached Discord" and _said() == []
    assert [h["note"] for h in ap.load()[ap.DIGEST] if h["brief"]] == ["queue was down 20m, back before the hold"]
    assert "brief outages: queue was down 20m, back before the hold" in ap.digest_line(ap.load()[ap.DIGEST], T + 7200)
    _due(T + 3600)
    assert not [x for x in _said() if "not working" in x or "working again" in x]


def test_the_digest_is_one_line_once_a_day_after_its_hour(hook, live):
    _env_file(hook)
    day = time.mktime((2026, 12, 3, 3, 0, 0, 0, 0, -1))
    for i in range(3):
        _fire("memory", "memory_pressure", "memory pressure level 2", day + i)
    _fire("disk", "system_data", "space free 44.0 GB", day + 5)
    assert _due(day + 3600) == [] and _said() == []
    at = time.mktime((2026, 12, 3, ap.DIGEST_HOUR, 5, 0, 0, 0, -1))
    assert len(_due(at)) == 1 and len(_said()) == 1
    assert "4 alert(s) held back" in _said()[0] and "memory x3, disk x1" in _said()[0] and "\n" not in _said()[0]
    assert _due(at + 600) == [] and len(_said()) == 1
    _fire("memory", "memory_pressure", "memory pressure level 2", at + 700)
    assert _due(at + 900) == [] and len(_said()) == 1
    assert len(_due(at + 86400 + 60)) == 1 and "1 alert(s) held back" in _said()[1]


def test_a_lasting_outage_reminds_at_most_every_remind_seconds(hook, live):
    _env_file(hook)
    _fire("service", "service_gateway", "failed protocol test", T)
    _due(T + HOLD)
    for dt in (HOLD + 600, HOLD + REMIND - 1):
        assert _due(T + dt) == []
    assert len(_due(T + HOLD + REMIND)) == 1
    assert _said()[1].startswith(f"{monitor.TITLE}: Still not working: gateway, for ")
    assert _due(T + HOLD + REMIND + 60) == [] and len(_said()) == 2


def test_an_open_alert_the_state_never_saw_is_adopted_and_posted_once_it_has_lasted(hook, live):
    _env_file(hook)
    monitor.record({"at": T, "kind": "service", "service": "screen", "event": "", "description": "locked out since 11-21"})
    assert _due(T + HOLD - 1) == [] and len(_due(T + HOLD)) == 1
    assert "locked out since 11-21" in _said()[0] and _due(T + HOLD + 5) == []


def test_an_outage_closed_without_a_recovery_alert_ends_once_and_a_blind_pass_ends_nothing(hook, live):
    _env_file(hook)
    _fire("deploy", "deploy", "deploy 6a400ae0 failed", T)
    _due(T + HOLD)
    assert monitor.govern([], T + HOLD + 300, complete=False) == [] and len(_said()) == 1
    assert len(monitor.govern([], T + HOLD + 600)) == 1
    assert _said()[-1].endswith("SoHoT is working again: deploys, after 1h 10m")
    assert monitor.govern([], T + HOLD + 900) == [] and len(_said()) == 2


def test_a_condition_seen_late_dates_its_hold_from_its_own_since(hook, live):
    _env_file(hook)
    since = T - 7200
    monitor.alert("needs-you", {"MONIT_SERVICE": "needs-you/egress-stopped", "MONIT_DESCRIPTION": "stopped", "MONIT_SINCE": str(since)},
                  clock=lambda: T, measure=lambda: [])
    assert len(_due(T)) == 1 and "for 2h" in _said()[0]


@pytest.mark.gauntlet("each-half-verified-against-its-own-spec-the-seam-against-nothing", site="env:MONIT_SINCE")
def test_the_needs_you_pass_hands_a_conditions_since_to_the_alert_it_sends(monkeypatch):
    sent = []
    cond = needs_you.cond("egress-stopped", "Fetching is stopped for the day", "quota", since=T - 100, source="egress")
    monkeypatch.setattr(needs_you, "conditions", lambda r_: [cond])
    needs_you.sync({"generated": T, "stops": {"monit": {"open": []}}}, send=lambda kind, env, home=None: sent.append((kind, env)))
    assert sent[0][1]["MONIT_SINCE"] == str(T - 100) and sent[0][1]["MONIT_SERVICE"] == "needs-you/egress-stopped"


@pytest.mark.gauntlet("a-closed-table-fronting-an-open-set", site="harness/alert_policy.py:KIND_OUTAGE")
def test_every_alert_kind_is_an_outage_a_warning_or_decided_by_its_name():
    named = {"service", "needs-you", monitor.RECOVERED}
    assert set(monitor.KINDS) - named == set(ap.KIND_OUTAGE) | set(ap.DIGEST_KINDS)
    assert not set(ap.KIND_OUTAGE) & set(ap.DIGEST_KINDS)


@pytest.mark.gauntlet("a-closed-table-fronting-an-open-set", site="harness/alert_policy.py:SERVICE_OUTAGE")
def test_every_watched_service_is_an_outage_or_a_warning_and_an_unknown_one_is_a_warning():
    for name, *_ in monitor.SERVICES:
        assert (f"service_{name}" in ap.SERVICE_OUTAGE) != (f"service_{name}" in ap.DIGEST_SERVICES)
    assert ap.outage("service", "service_unheard_of") == "" and ap.outage("nonesuch", "x") == ""


@pytest.mark.gauntlet("a-closed-table-fronting-an-open-set", site="harness/alert_policy.py:NEEDS_YOU_OUTAGE")
def test_every_needs_you_key_is_an_outage_or_a_warning():
    src = open(needs_you.__file__, encoding="utf-8").read()
    literal = set(re.findall(r'cond\("([a-z-]+)"', src))
    prefixes = set(re.findall(r'cond\(f"([a-z-]+-)\{', src))
    for key in literal:
        assert key in ap.NEEDS_YOU_OUTAGE or key.startswith(ap.DIGEST_KEYS), key
    for pre in prefixes:
        assert pre.startswith(ap.DIGEST_KEYS) or any(k.startswith(pre) for k in ap.NEEDS_YOU_OUTAGE), pre
    assert not set(ap.NEEDS_YOU_OUTAGE) & set(ap.DIGEST_KEYS)
    assert ap.outage("needs-you", "needs-you/job-failed-9") == "" and ap.outage("needs-you", "needs-you/egress-stopped") == "fetching"


@posix
def test_a_refused_main_tip_leaves_a_mark_whose_since_holds_until_a_deploy_queues(world, alerts):  # noqa: F811
    assert deploy.tip_mark() is None
    _commit(world["work"], {"f": "two\n"}, "two")
    now = T
    deploy.poll(src=world["link"], green=lambda sha: (False, "local-gate failed on its tree"), environ={}, now=now)
    first = deploy.tip_mark()
    assert first["why"] == "local-gate failed on its tree" and first["since"] == now
    deploy.poll(src=world["link"], green=lambda sha: (False, "local-gate still failing"), environ={}, now=now + 1800)
    again = deploy.tip_mark()
    assert again["since"] == now and again["why"] == "local-gate still failing" and again["sha"] == first["sha"]
    assert deploy.poll(src=world["link"], green=_green, environ={})["queued"]
    assert deploy.tip_mark() is None


def test_the_needs_you_band_names_a_red_tip_and_alerts_it(tmp_path):
    from tests.test_needs_you_2134 import gather
    r = gather(tmp_path)
    r["stops"]["tip"] = {"mark": {"sha": "6a400ae0" + "0" * 32, "why": "local-gate failed", "since": T - 7200}}
    got = next(c for c in needs_you.conditions(r) if c["key"] == "deploy-main-red")
    assert got["alert"] and got["since"] == T - 7200 and "6a400ae00000" in got["why"] and ap.outage("needs-you", needs_you.SERVICE + got["key"]) == "deploys"


def test_the_status_page_probe_says_what_failed_and_monit_checks_it(tmp_path):
    class _Got:
        status = 200
        __enter__ = lambda self: self  # noqa: E731
        __exit__ = lambda self, *a: False  # noqa: E731
    seen = []
    assert status_probe.probe(opener=lambda u, timeout: seen.append((u, timeout)) or _Got()) == ""
    assert seen == [("http://127.0.0.1:8899/status.json", status_probe.STATUS_PROBE_S)]

    def slow(u, timeout):
        raise TimeoutError("timed out")
    assert "did not answer within 20 s" in status_probe.probe(opener=slow)

    def refused(u, timeout):
        raise urllib.error.HTTPError(u, 500, "boom", {}, None)
    assert status_probe.probe(opener=refused) == "the status page answered HTTP 500"
    _Got.status = 503
    assert status_probe.probe(opener=lambda u, timeout: _Got()) == "the status page answered HTTP 503"
    from tests.test_monitor_1485 import _spec
    text = monitor.render(_spec(tmp_path))
    block = text[text.index("check program status_page"):].split("\n\n")[0]
    assert "monit-status.sh" in block and "then exec" in block and "monit-alert.sh service" in block


MONIT_LOG = """[2026-12-02T10:00:00-0500] info     : 'service_gateway' exec: '/usr/bin/env PATH=/x LOCALHARNESS_HOME=/h /r/scripts/monit-alert.sh service'
'service_gateway' exec: '/usr/bin/env PATH=/x /r/scripts/monit-alert.sh service'
[2026-12-02T12:00:00-0500] info     : 'service_gateway' exec: '/usr/bin/env PATH=/x LOCALHARNESS_HOME=/h /r/scripts/monit-alert.sh recovered'
[2026-12-02T12:30:00-0500] info     : 'memory_pressure' exec: '/usr/bin/env /r/scripts/monit-alert.sh memory'
[2026-12-02T12:31:00-0500] info     : Awakened by User defined signal 1
"""


def test_the_replay_reads_monit_logs_exec_lines_and_runs_them_through_the_policy():
    events = ap.monit_events(MONIT_LOG)
    assert [(e["kind"], e["service"]) for e in events] == [("service", "service_gateway"), ("recovered", "service_gateway"), ("memory", "memory_pressure")]
    rows = [{"at": events[0]["at"] + 30, "kind": "service", "service": "service_gateway", "description": "failed protocol test"},
            {"at": events[0]["at"] + 600, "kind": "du", "service": "x", "description": "growers"},
            {"at": events[1]["at"] + 2400, "kind": "needs-you", "service": "needs-you/egress-stopped", "description": "stopped"}]
    got = ap.merged(events, rows)
    assert len(got) == 4 and got[0]["description"] == "failed protocol test" and got[-1]["service"] == "needs-you/egress-stopped"
    done = ap.replay(got, got[0]["at"] - 60, got[-1]["at"] + 7200, lead_s=300.0)
    said = [t for _, t in done["posts"]]
    assert len(said) == 4 and said[0].startswith("SoHoT is not working: gateway, for 1h") and said[1] == "SoHoT is working again: gateway, after 2h 5m"
    assert "SoHoT digest" in said[2] and "memory x1" in said[2] and said[3].startswith("SoHoT is not working: fetching")
    assert done["open"] == {"needs-you/egress-stopped": "fetching"} and done["still_held"] == {}
