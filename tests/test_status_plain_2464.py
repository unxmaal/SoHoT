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
    c("watchdog-stale", "The watchdog has not completed a run", "the last one finished 50 min ago", since=NOW - 3000,
      facts={"pid": 4242, "started": NOW - 2000}, none="its log shows where a run stopped"),
    c("fseventsd-runaway", "fseventsd is holding 4.7 GiB", "pid 81279, +0.63 GiB per hour", since=NOW - 3600, facts={"pid": 81279, "gib": 4.7},
      none="save evidence first, then sudo kill -TERM the pid"),
    c("fseventsd-restart-failed", "The automatic fseventsd restart did not complete", "pid 81279 at 6.9 GiB: still alive after KILL", since=NOW - 1800,
      facts={"pid": 81279, "gib": 6.9, "evidence": "/ev/set"}, none="the daemon's log line says why"),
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


IDS = [f"org{i}/Model-{i}B-GGUF" for i in range(62)]
MODEL_ID = re.compile(r"[\w.-]+/[\w.-]*\d[\w.-]*|\b\w+:llamacpp:\S+")


def lower(tmp_path):
    from harness import knobs
    r = render(tmp_path, [])
    nodes = [("sweep", 5, 260), ("inspect", 300, 255), ("rank", 255, 213), ("fetch", 213, 3), ("screen", 21, 0), ("measure", 53, 6), ("adopt", 6, 0)]
    r["discovery_flow"] = {
        "as_of": NOW, "since": NOW - 7 * DAY, "until": NOW, "cycle": "1",
        "nodes": [{"name": n, "in": i, "out": o, "seconds": 60, "redone": {"gib": 0}} for n, i, o in nodes],
        "edges": [{"src": a[0], "dst": b[0], "n": a[2], "repeats": ([{"name": x, "n": 2, "kind": "fetch"} for x in IDS[:5]] if a[0] == "rank" else [])}
                  for a, b in zip(nodes, nodes[1:])],
        "leaks": [{"key": "backlog", "n": 62, "text": "62 screened candidate(s) wait for measure; it finished 6 run(s) in 7 d"},
                  {"key": "power", "n": 3, "text": "3 measure run(s) started with power below 0.8: web 0.41"}],
        "refused": {"n": 0, "rows": [], "gib": 0}, "egress": {"windows": []},
        "wip": [{"lane": "code", "used": 62, "limit": 2, "names": IDS, "closed": False},
                {"lane": "image", "used": 0, "limit": 2, "names": [], "closed": True}]}
    r["pipeline_yield"] = {"as_of": NOW, "windows": {"7": {"lanes": [
        {"lane": "code", "hours_per_decided": 12.4, "hours_per_adoption": None, "adopted": 0, "plausible": 3, "undecided_share": 0.8, "red": True,
         "gib": 140.0, "wasted_gib": 60.5, "wasted_undecided_gib": 40.0, "wasted_again_gib": 20.5}]}}}
    r["features"] = {"as_of": NOW, "rows": [
        {"kind": "unit", "name": "mlx", "state": "broken", "by": "loaded, idle, last exit 2", "since": None},
        {"kind": "switch", "name": "SOH_FOO", "state": "on", "by": "env, read by x.y", "since": None}]}
    r["summary"] = sw.summary(r, NOW)
    r["panels"] = sw.panels(r, NOW)
    return r, {k for k in knobs.KNOBS if "_" in k}


def test_no_lower_panel_shows_a_knob_name_or_a_wall_of_model_ids(tmp_path):
    r, knob_names = lower(tmp_path)
    page = sp.page(r, NOW, token="tok")
    for name, text in (("page", visible(page)), ("flow", visible(sv._flow(r["discovery_flow"], NOW, [], r["panels"]))),
                       ("yield", visible(sv._yield(r["pipeline_yield"], NOW, r["panels"]))),
                       ("features", visible(sv._features(r["features"], NOW, None, r["panels"])))):
        assert not [k for k in knob_names if re.search(rf"\b{re.escape(k)}\b", text)], (name, text[:300])
        assert len(MODEL_ID.findall(text)) <= 3, (name, MODEL_ID.findall(text)[:5])
    assert "measure_wip" in page and IDS[0] in page


def test_the_wip_panel_leads_with_what_it_blocks_and_folds_the_names(tmp_path):
    r, _ = lower(tmp_path)
    html = sv._flow(r["discovery_flow"], NOW, [], r["panels"])
    assert "Code: 62 models are waiting for a full measurement (limit 2), so no new code models are being screened." in visible(html)
    assert "Image: closed" in visible(html) and "62 of 2" not in visible(html)
    raw = re.search(r"data-wip='code'.*?(<details class='raw'>.*?</details>)", html, re.S).group(1)
    assert all(i in raw for i in IDS) and "measure_wip" in raw and "code 62 of 2" in raw


def test_a_repeat_list_over_three_becomes_a_count_with_the_names_in_details(tmp_path):
    r, _ = lower(tmp_path)
    html = sv._flow(r["discovery_flow"], NOW, [], r["panels"])
    assert "5 models were handled more than once between steps." in visible(html) and IDS[0] not in visible(html)
    assert IDS[4] in re.search(r"data-repeat='many'.*?</details>", html, re.S).group()
    r["discovery_flow"]["edges"][2]["repeats"] = r["discovery_flow"]["edges"][2]["repeats"][:2]
    assert IDS[0] in visible(sv._flow(r["discovery_flow"], NOW, []))


def test_the_flow_says_where_it_is_stuck_and_how_fast_measuring_finishes(tmp_path):
    r, _ = lower(tmp_path)
    assert r["panels"]["flow"]["lead"] == ["Nothing got through the quick screen in the last 7 days: 21 models went in and none came out.",
                                          "Full measurements finish about 0.9 a day."]


def test_the_tiles_speak_plain_and_keep_the_raw_lines_in_details(tmp_path):
    r, knob_names = lower(tmp_path)
    tiles = r["panels"]["tiles"]
    for name in ("Deploy", "Monitor", "Services", "Store", "Discovery"):
        body = " ".join(tiles[name]["lines"])
        assert not BANNED.search(body) and not [k for k in knob_names if k in body] and not re.search(r"\b[0-9a-f]{8}\b", body), (name, body)
        assert tiles[name]["details"], name
    assert any("schema" in x for x in tiles["Store"]["details"])
    page = sp.page(r, NOW, token="tok")
    assert "The store, the database behind this page, is up." in page
    assert "class='raw'" in page


def test_the_json_keeps_every_field_and_the_plain_words_beside_them(tmp_path):
    r, _ = lower(tmp_path)
    wire = json.loads(sp.as_json(r))
    assert len(wire["discovery_flow"]["wip"][0]["names"]) == 62 and wire["discovery_flow"]["leaks"][0]["text"].startswith("62 screened")
    assert wire["panels"]["wip"]["lines"][0]["text"].startswith("Code: 62 models are waiting")
    assert wire["panels"]["yield"]["lines"][0]["red"] is True
    assert "features need a look" in wire["panels"]["features"]


@pytest.mark.gauntlet("a-closed-table-fronting-an-open-set", site="harness/status_words.py:_STAGE")
def test_a_step_the_table_does_not_name_is_shown_by_its_own_name():
    fl = {"since": 0, "until": 86400, "nodes": [{"name": "mystery", "in": 4, "out": 0}, {"name": "measure", "in": 1, "out": 1}]}
    assert sw.flow_words(fl)["lead"][0].startswith("Nothing got through mystery in the last 1 days: 4 models went in")
