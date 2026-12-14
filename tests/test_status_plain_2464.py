"""#2464: the status page's top speaks plain English: a verdict that matches its items, ranked asks, no internals in headline text."""
from __future__ import annotations

import json
import re

import pytest
from test_needs_you_2134 import NOW, gather

from harness import needs_you, status_page as sp, status_view as sv, status_words as sw

DAY = 86400.0
BANNED = re.compile(r"\brc\b|\bNone\b|\b[Nn]ever\b|\bp-?\d+\b|\b[Ee]ffective\b|harness_error|cycle \d+|\S+:\S+:\S+|[A-Za-z][\w-]*/[\w.-]*\d[\w.-]*|\b[0-9a-f]{12,}\b")
NO_CHANGE = "Nothing needs you"


def c(key, title, why="", **kw):
    return needs_you.cond(key, title, why, **kw)


PIN = "set TRANSFORMERS_PIN in scripts/versions.sh (now 5.17.0) and regenerate its model-type snapshot; the stop clears once the repo pins 5.22.1"
SAMPLES = [
    c("serving-failing", "Lanes the serving probe cannot use: web, svg", "web: HTTP 404", since=NOW - 600, none="the probe calls each lane",
      facts={"lanes": ["web", "svg"]}),
    c("lane-cannot-generate", "The extract lane cannot generate", "no tokens", since=NOW - 600),
    c("gateway-degraded", "The gateway serves no lane aliases", "empty", since=NOW - 600),
    c("store-down", "The store is down", "unreachable", since=NOW - 600),
    c("service-gateway", "gateway is not answering", "rc 7", since=NOW - 600),
    c("monit-down", "Monit is not running", "stopped", none="nothing watches the machine"),
    c("monit-memory_pressure", "Memory pressure is high", "", none="it clears when the load ends", since=NOW - 7200,
      facts={"kind": "memory", "service": "memory_pressure"}),
    c("monit-models_volume", "models_volume needs attention", "", none="free space on that volume", since=NOW - 7200,
      facts={"kind": "disk", "service": "models_volume"}),
    c("monit-unread", "Monit was not read", "boom"),
    c("check-queue_moves", "Check queue_moves is Status failed", ""),
    c("queue-paused", "The queue is paused: no job starts", "benchmarks, by the owner", since=NOW - 3 * 3600, fix=[("queue_resume", "")]),
    c("hold-benchmarks", "Benchmarks held: no sweep, reverify or measurement job starts", "owner said so", since=NOW - 3600),
    c("capacity-starved", "Evals have no memory left over by serving", "0 GiB", since=NOW - 3600),
    c("unit-mlx", "The mlx unit is down", "exit 1", since=NOW - 3600, fix=[("unit_restart", "mlx")]),
    c("node-styx", "Node styx is down", "out 30 min in the last 24 h", none="it is another machine"),
    c("deploy-failing", "Deploys are failing", "2 in a row, last smoke failed rc 1", since=NOW - 900),
    c("deploy-main-red", "Main's newest commit has no passing local-gate result", "806157e6aaaa: red", since=NOW - 900),
    c("deploy-not-serving", "Main's newest commit passed the gate but no release serves it", "806157e6aaaa merged 2 h ago", since=NOW - 900),
    c("deploy-blocked", "A deploy is blocked", "waiting on job 44", since=NOW - 900),
    c("deploys-paused", "Deploys are paused: none is queued", "by owner", since=NOW - 900),
    c("discovery-stalled", "The discovery loop has stalled", "running: measure, step 9 of 9, a:b:c", since=NOW - 3600),
    c("discovery-failed", "The discovery loop failed", "rc 1", since=NOW - 3600),
    c("discovery-off", "Discovery is not running on its schedule", "late", since=NOW - 3600),
    c("discovery-screens-nothing", "Discovery screens nothing", "no screen since 2026-12-10 while 311 candidate(s) wait", since=NOW - 3600),
    c("discovery-no-decision", "Discovery decides nothing", "48 discovery cycle(s) finished since the last verdict", since=NOW - DAY,
      none="the lane gate, runner gaps or memory hold every candidate: soh lane-gate status, soh funnel"),
    c("feed-dead-arxiv", "Discovery source arxiv is dead", "3 reads in a row failed: HTTP 500", since=NOW - DAY,
      none="fix its URL in harness/feeds.py or retire it there with the reason"),
    c("reddit-credentials", "Reddit sources are off", 'no reddit credentials: register a "script" app at reddit.com/prefs/apps',
      none="a one-time owner step"),
    c("gate-stranded", "A merge gate pass died", "1 verdict(s) stay pending with no pass running: abc", since=NOW - 3600),
    c("router-stale", "The router's model list is stale", "2 listed with no file", since=NOW - 3600),
    c("confirm-jobs-piled", "Held holdout wins have paused confirm jobs piled up", "5 jobs", since=NOW - 3600),
    c("reverify-stalled-web", "Reverify of web stopped: its cases gap did not close", "gap 3", since=NOW - DAY,
      none="soh reverify --lane web --dry-run, soh incumbent-fill"),
    c("job-failed-6001", "A job failed: job 6001 (command: discover measure (cycle 1797233253))", "exit code 2", since=NOW - 7200,
      fix=[("job_retry", "6001")], facts={"kind": "command", "title": "discover measure (cycle 1797233253)"}),
    c("job-stuck-6002", "A job is stuck: job 6002 (command: reverify web: best-of:3:q3-4b)", "running past 4 h", since=NOW - 7200,
      fix=[("job_cancel", "6002")], facts={"kind": "command", "title": "reverify web: best-of:3:q3-4b"}),
    c("job-paused-6003", "A job is paused: job 6003 (command: weekly canary)", "paused", since=NOW - 7200, fix=[("job_cancel", "6003")],
      facts={"kind": "command", "title": "weekly canary"}),
    c("incumbent-down-web", "The web lane's incumbent fails on its own",
      'best-of:3:q3-4b answered none of its first cases measuring apple/LensVLM-9B: every one harness_error (warm-up: gateway returned HTTP 404: {"error": "Cannot',
      since=NOW - 2 * DAY, none="repair the runner; the next paired run that finishes in this lane clears it"),
    c("holdout-source-foo", "A holdout source is unusable", "no cases", since=NOW - DAY, none="restore the source"),
    c("canary-failing", "The canary did not run", "the discovery loop was still running after 3 h", none="fix what its receipt names"),
    c("picks-7", "Pick the better image output", "3 of 6 blind pairs wait for you", since=NOW - DAY, pairs=[]),
    c("egress-stopped", "Fetching is stopped for the day", "mlx-community/Boogu-Image-0.1-Edit-4bit: egress over the last 30 days",
      none="it lifts at midnight"),
    c("egress-24h", "The 24 h download cap is 85% used", "", none="the window rolls"),
    c("runtime-pin-transformers", "Move the transformers pin to 5.22.1",
      "transformers 5.17.0 -> 5.22.1: 1 of 4 waiting decline(s) build on it; every incumbent held, so the pin can move", since=NOW - 39 * DAY, none=PIN,
      facts={"runtime": "transformers", "version": "5.22.1", "pin": "5.17.0", "file": "scripts/versions.sh", "name": "TRANSFORMERS_PIN"}),
    c("unread-queue", "Queue was not read", "OSError", source="queue"),
]


def pick(*keys):
    return [x for x in SAMPLES if x["key"] in keys]


PIN_ONLY = pick("runtime-pin-transformers")


def render(tmp_path, conds, **q):
    r = gather(tmp_path)
    r["needs_you"] = conds
    r["queue"].update({"running": [{"id": 6342, "kind": "command", "title": "discover measure (cycle 1797233253)", "started_at": NOW - 3300}],
                       "pending": 4, "waiting": [
                           {"id": 6348, "kind": "command", "title": "#2463 web: code model vs incumbent (holdout)", "priority": 0, "age_s": 60,
                            "effective": 0.0, "held": False},
                           {"id": 6346, "kind": "command", "title": "reverify web: best-of:3:q3-4b", "priority": -10, "age_s": 7200,
                            "effective": -9.0, "held": False}], **q})
    r["discovery"].update({"status": "running", "started": NOW - 3300, "finished": None, "rc": None, "next": NOW + 3 * 3600,
                           "line": "discovery loop running: measure, step 9 of 9, t-kl:llamacpp:Ornith-1.5-35B-Q4 (1 of 171); started 54m ago"})
    r["summary"] = sw.summary(r, NOW)
    return r


def words(s: dict) -> list[str]:
    out = [s["headline"], *s["now"], *s["next"]]
    for role in ("users", "owner", "machine"):
        for i in s[role]:
            out += [i["what"], i["why"], i["action"]]
    return out


def visible(html: str) -> str:
    """The page text a reader sees without opening anything: details folded away."""
    body = re.sub(r"<details.*?</details>", " ", html, flags=re.S)
    body = re.sub(r"<script.*?</script>|<style.*?</style>", " ", body, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))


def test_every_known_item_kind_reads_plain(tmp_path):
    r = render(tmp_path, SAMPLES)
    s = r["summary"]
    bad = [(w, m.group()) for w in words(s) for m in [BANNED.search(w)] if m]
    assert not bad, bad
    assert {i["key"] for role in ("users", "owner", "machine") for i in s[role]} == {x["key"] for x in SAMPLES}
    assert all(i["what"].endswith(".") and i["action"] for role in ("users", "owner", "machine") for i in s[role])


def test_every_condition_the_band_can_raise_has_a_plain_rule():
    src = open(needs_you.__file__, encoding="utf-8").read()
    keys = set(re.findall(r'cond\("([a-z-]+)"', src)) | set(re.findall(r'cond\(f"([a-z-]+-)\{', src))
    prefixes = [p for p, *_ in sw.RULES]
    assert not [k for k in keys if not any(k.startswith(p) for p in prefixes)]
    assert not [p for p in prefixes if not any(x["key"].startswith(p) for x in SAMPLES)], "a rule no fixture exercises"


def test_the_rendered_top_names_no_internals_outside_details(tmp_path):
    r = render(tmp_path, SAMPLES)
    top = visible(sv._band(r, NOW, "tok") + sv._now_next(r, NOW))
    assert not BANNED.search(top), BANNED.search(top).group()
    tiles = [t["headline"] for t in sv.tiles(r, NOW)]
    assert not [h for h in tiles if BANNED.search(h)], tiles


def test_the_header_never_says_nothing_needs_you_while_an_owner_item_exists(tmp_path):
    r = render(tmp_path, PIN_ONLY)
    assert r["summary"]["headline"] == "1 thing needs you. Nothing is broken for users."
    page = sp.page(r, NOW, token="tok")
    assert NO_CHANGE not in visible(page) and "1 thing needs you" in page and "data-needs='1'" in page
    only_machine = render(tmp_path, pick("egress-stopped", "canary-failing"))
    assert only_machine["summary"]["headline"] == "Nothing needs you. 2 stops clear on their own."
    assert render(tmp_path, [])["summary"]["headline"] == "All clear. Nothing is stopped."


def test_a_pin_item_names_the_file_variable_and_version_from_its_facts(tmp_path):
    (item,) = render(tmp_path, PIN_ONLY)["summary"]["owner"]
    assert item["action"] == "In scripts/versions.sh, set TRANSFORMERS_PIN to 5.22.1, regenerate the model-type snapshot, and merge it."
    assert item["what"] == "A newer transformers release (5.22.1) is ready; the repo still pins 5.17.0."


def test_the_pins_and_credentials_the_issue_names_count_as_owner_items(tmp_path):
    s = render(tmp_path, pick("runtime-pin-transformers", "incumbent-down-web", "reddit-credentials", "egress-stopped", "canary-failing"))["summary"]
    assert [i["key"] for i in s["owner"]] == ["incumbent-down-web", "runtime-pin-transformers", "reddit-credentials"]
    assert s["headline"] == "3 things need you. Nothing is broken for users."
    assert {i["key"] for i in s["machine"]} == {"egress-stopped", "canary-failing"}


def test_something_broken_for_users_comes_first_and_is_said_first(tmp_path):
    s = render(tmp_path, pick("serving-failing", "runtime-pin-transformers", "service-gateway"))["summary"]
    assert s["headline"].startswith("Something is broken for users right now.") and "1 other thing needs you" in s["headline"]
    assert {i["key"] for i in s["users"]} == {"serving-failing", "service-gateway"}
    page = sv._band(render(tmp_path, pick("serving-failing", "runtime-pin-transformers")), NOW, "tok")
    assert page.index("Broken for users") < page.index("Needs you")


def test_asks_are_ranked_by_impact_not_age(tmp_path):
    order = [i["key"] for i in render(tmp_path, pick("incumbent-down-web", "runtime-pin-transformers"))["summary"]["owner"]]
    assert order.index("incumbent-down-web") < order.index("runtime-pin-transformers")


def test_the_page_and_the_json_carry_the_same_words(tmp_path):
    r = render(tmp_path, SAMPLES)
    wire = json.loads(sp.as_json(r))
    assert wire["summary"]["headline"] == r["summary"]["headline"] and wire["summary"]["owner"][0]["details"]["raw"]
    page = sp.page(r, NOW, token="tok")
    for w in words(r["summary"]):
        assert sv.esc(w) in page, w
    r["summary"]["headline"] = "SENTINEL HEADLINE"
    assert "SENTINEL HEADLINE" in sp.page(r, NOW, token="tok")
    live = gather(tmp_path)
    assert live["summary"]["headline"] == sw.summary(live, live["generated"])["headline"]


def test_raw_internals_stay_in_the_per_item_details(tmp_path):
    r = render(tmp_path, pick("incumbent-down-web"))
    page = sv._band(r, NOW, "tok")
    details = re.search(r"<details class='raw'>.*?</details>", page, re.S).group()
    assert "harness_error" in details and "incumbent-down-web" in details and "harness_error" not in visible(page)


def test_the_machine_now_and_next_say_what_runs_and_roughly_when(tmp_path):
    s = render(tmp_path, [])["summary"]
    assert s["now"] == ["Discovery is running its measure step (9 of 9), started " + sw._clock(NOW - 3300) + "."]
    assert s["next"][0].startswith("Up next: web: code model vs incumbent (holdout) (waiting 1 min)")
    assert any("Re-checking the web lane" in x and "waiting 2 h" in x for x in s["next"])
    assert any(x.startswith("Discovery runs again around") for x in s["next"])


@pytest.mark.parametrize("kind,title,want", [("command", "discover measure (cycle 1797233253)", "Discovery step: measure"),
                                              ("command", "#2463 svg: code model vs incumbent (holdout)", "svg: code model vs incumbent (holdout)"),
                                              ("command", "weekly canary", "The weekly health check"),
                                              ("command", "reverify web: best-of:3:q3-4b", "Re-checking the web lane's current best model")])
def test_job_titles_lose_their_ids_and_specs(kind, title, want):
    assert sw.job_words(kind, title) == want
