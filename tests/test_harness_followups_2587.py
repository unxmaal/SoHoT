"""Harness intake follow-ups: reopening a declined harness verdict, stuck source repos, drafted declarations (#2587)."""
from __future__ import annotations

import io
import json
import urllib.error

import pytest
import yaml

from harness import harness_drafts as drafts
from harness import harness_intake as intake
from harness import harnesses, methods, reasons
from harness import memory_store as ms
from harness.commands import loop
from harness.memory_store import revisit

FIX = "2026-12-22T14:50:40Z"
BEFORE = 1_797_000_000.0
AFTER = 1_798_000_000.0


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def row(conn, name, *, kind="repo", category=ms.TOOL, registry="github"):
    ms.record(conn, ms.Seen(name=name, source="harness-search-coding-agent", url=f"https://github.com/{name}", why=name, kind=kind,
                            registry=registry, category=category))
    conn.commit()


def cross(conn, spec, outcome="queued", tier=ms.INSPECT, at=BEFORE, **kw):
    ms.record(conn, ms.Seen(name=spec, source=methods.CROSSING_SOURCE, kind=methods.CROSSING_KIND, lane="agent", resolved=spec, why=spec))
    ms.decide(conn, spec, outcome, tier=tier, at=at, **kw)


def held(conn, name):
    return conn.execute("SELECT p.state, v.tier, v.reason, v.event, v.until, v.detail, v.reopen_kind FROM proposals p "
                        "JOIN verdicts v ON v.id = p.state_verdict_id WHERE p.name = ?", (name,)).fetchone()


def state(conn, name):
    return conn.execute("SELECT state FROM proposals WHERE name = ?", (name,)).fetchone()[0]


def mini():
    return {d.name: d for d in harnesses.load()}["mini-swe-agent"]


# --- a harness-owned reopen of a declined verdict ----------------------------------------------------------------------

def test_mini_swe_agent_declares_the_fix_its_earlier_declines_predate():
    entry = mini().reopen[0]
    assert entry.before == FIX and "#2586" in entry.why and "empty answer" in entry.why


def test_a_decline_from_before_the_fix_is_reopened_with_the_reason_recorded(conn):
    cross(conn, "mini-swe-agent:llamacpp:m", "declined", ms.SCREEN, reason=reasons.CANDIDATE, until="limit:screen_cases>6",
          failure_class=reasons.CONTENT_FAILED, detail="final answer lacks 6020")
    got = intake.reopen(conn)
    assert [r["name"] for r in got] == ["mini-swe-agent:llamacpp:m"]
    h = held(conn, "mini-swe-agent:llamacpp:m")
    assert (h["state"], h["tier"], h["reason"], h["event"], h["reopen_kind"]) == ("queued", ms.INSPECT, reasons.REOPENED, intake.REOPENED,
                                                                              "retraction")
    assert "empty answer" in h["detail"] and "mini-swe-agent" in h["detail"] and FIX in h["detail"]


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null",
                      site="harness/harness_intake.py:declined:verdicts")
def test_a_decline_another_machine_recorded_is_reopened_too_because_the_parser_fault_was_in_the_code_not_the_box(conn):
    cross(conn, "mini-swe-agent:llamacpp:m", "declined", ms.SCREEN, reason=reasons.CANDIDATE)
    box = conn.execute("INSERT INTO machines (fingerprint, first_seen, last_seen) VALUES ('other-box', 0, 0)").lastrowid
    conn.execute("UPDATE verdicts SET machine_id = ? WHERE id = (SELECT state_verdict_id FROM proposals WHERE name = ?)",
                 (box, "mini-swe-agent:llamacpp:m"))
    conn.commit()
    assert [r["name"] for r in intake.reopen(conn)] == ["mini-swe-agent:llamacpp:m"]


def test_a_second_pass_reopens_nothing_and_a_decline_after_the_fix_stands(conn):
    cross(conn, "mini-swe-agent:llamacpp:m", "declined", ms.SCREEN, reason=reasons.CANDIDATE, at=BEFORE, detail="old")
    assert len(intake.reopen(conn)) == 1
    ms.decide(conn, "mini-swe-agent:llamacpp:m", "declined", tier=ms.SCREEN, reason=reasons.CANDIDATE, at=AFTER, detail="new code, same answer")
    assert intake.reopen(conn) == []
    assert held(conn, "mini-swe-agent:llamacpp:m")["state"] == "declined"


def test_only_the_declared_harness_and_only_a_declined_non_owner_verdict_is_reopened(conn):
    cross(conn, "gptme:llamacpp:m", "declined", ms.SCREEN, reason=reasons.CANDIDATE)
    cross(conn, "mini-swe-agent:llamacpp:owner", "declined", ms.SCREEN, reason=reasons.OWNER)
    cross(conn, "mini-swe-agent:llamacpp:kept", "measured", ms.MEASURE, reason=reasons.CANDIDATE)
    cross(conn, "mini-swe-agent:llamacpp:waiting")
    assert intake.reopen(conn) == []
    assert [held(conn, n)["state"] for n in ("gptme:llamacpp:m", "mini-swe-agent:llamacpp:owner", "mini-swe-agent:llamacpp:kept",
                                             "mini-swe-agent:llamacpp:waiting")] == ["declined", "declined", "measured", "queued"]


@pytest.mark.parametrize("entry,message", [({"before": "last week", "why": "x"}, "ISO-8601"), ({"before": FIX, "why": " "}, "names why"),
                                           ({"before": "", "why": "x"}, "ISO-8601")])
def test_a_reopen_entry_that_cannot_be_applied_fails_to_load(entry, message):
    base = {d.name: d for d in harnesses.load()}["verify-first"]
    row_ = {"name": "v", "source": "in-repo", "pin": "1", "runner": "workflow", "lanes": ["agent"], "workflow": base.workflow, "reopen": [entry]}
    with pytest.raises(ValueError, match=message):
        harnesses.from_row(row_)


def test_the_loop_applies_the_reopen_before_it_inspects():
    fns = [fn for fn, _ in loop._repairs(__import__("argparse").Namespace())]
    assert fns.index(loop._reopen_harness_declines) > fns.index(loop._reopen_revisitable)
    assert fns.index(loop._settle_harness_repos) > fns.index(loop._reopen_harness_declines)


def test_the_loop_step_reopens_a_stale_decline_and_says_so(conn, capsys):
    cross(conn, "mini-swe-agent:llamacpp:m", "declined", ms.SCREEN, reason=reasons.CANDIDATE)
    conn.commit()
    assert len(loop._reopen_harness_declines()) == 1
    assert "mini-swe-agent:llamacpp:m" in capsys.readouterr().out
    assert held(conn, "mini-swe-agent:llamacpp:m")["state"] == "queued"


# --- source repos nothing fetches ------------------------------------------------------------------------------------

def test_a_source_repo_a_declaration_installs_is_linked_to_its_crossings_from_any_waiting_state(conn):
    cross(conn, "gptme:llamacpp:m")
    row(conn, "gptme/gptme")
    row(conn, "swe-agent/mini-swe-agent")
    ms.decide(conn, "swe-agent/mini-swe-agent", "queued", tier=ms.FETCH, reason=reasons.HARNESS,
              detail="a source repository, not weights: nothing fetches it for a screen")
    got = {r.name: r for r in intake.intake(conn)}
    assert got["gptme/gptme"].declared == "gptme" and got["gptme/gptme"].crossings == ["gptme:llamacpp:m"]
    assert got["swe-agent/mini-swe-agent"].declared == "mini-swe-agent"
    assert [held(conn, n)["state"] for n in ("gptme/gptme", "swe-agent/mini-swe-agent")] == ["ignored", "ignored"]
    assert intake.intake(conn) == []


def test_a_source_repo_no_declaration_installs_is_declined_with_the_until_that_reopens_it(conn):
    row(conn, "ml-explore/mlx-lm")
    ms.decide(conn, "ml-explore/mlx-lm", "queued", tier=ms.FETCH, reason=reasons.HARNESS, detail="a source repository, not weights")
    got = intake.settle_undeclared(conn, home=None, pypi=lambda p: pytest.fail("a plain source repo is not looked up"))
    assert [(r.name, r.settled, r.drafted) for r in got] == [("ml-explore/mlx-lm", True, "")]
    h = held(conn, "ml-explore/mlx-lm")
    assert (h["state"], h["reason"], h["until"]) == ("declined", reasons.CANDIDATE, "declared:ml-explore/mlx-lm")
    assert "not weights" in h["detail"]
    assert intake.settle_undeclared(conn) == []


def test_the_repos_engine_trials_still_want_are_left_queued(conn):
    row(conn, "ml-explore/mlx-lm")
    row(conn, "ml-explore/mlx")
    got = intake.settle_undeclared(conn, keep={"ml-explore/mlx"})
    assert [r.name for r in got] == ["ml-explore/mlx-lm"]
    assert state(conn, "ml-explore/mlx") == ""


def test_a_declaration_that_installs_the_repo_meets_the_until_and_the_row_is_reopened(conn):
    row(conn, "acme/runner")
    intake.settle_undeclared(conn)
    assert revisit.until_met("declared:acme/runner", {"declared": {}}) is False
    assert revisit.until_met("declared:ACME/Runner", {"declared": {"acme/runner": object()}}) is True
    assert revisit.until_met("declared:gptme/gptme") is True
    assert revisit.until_met("declared:") is False
    revisit.requeue_revisitable(conn, facts={"declared": {"acme/runner": 1}})
    assert held(conn, "acme/runner")["state"] == "queued"
    assert [r.declared for r in intake.intake(conn, declared=[_declared("acme", "runner")]) if r.declared] == ["acme-runner"]
    assert held(conn, "acme/runner")["state"] == "ignored"


def _declared(owner, repo):
    d = {x.name: x for x in harnesses.load()}["gptme"]
    return type(d)(f"{owner}-{repo}", "n", f"https://github.com/{owner}/{repo}", "1.0.0", d.lanes, False, "external", d.external)


def test_the_loop_step_settles_the_waiting_repos_and_prints_what_became_of_them(conn, capsys):
    row(conn, "ml-explore/mlx-lm")
    row(conn, "gptme/gptme")
    assert len(loop._settle_harness_repos()) == 2
    out = capsys.readouterr().out
    assert "=== harness intake ===" in out and "1 declared" in out and "1 declined until a declaration" in out
    assert [held(conn, n)["state"] for n in ("ml-explore/mlx-lm", "gptme/gptme")] == ["declined", "ignored"]


# --- drafted declarations --------------------------------------------------------------------------------------------

def pypi_of(known):
    def look(package):
        if package not in known:
            return None
        return {"info": {"name": package, "version": known[package], "project_urls": {"Source": f"https://github.com/acme/{package}"}},
                "releases": {known[package]: [{"packagetype": "bdist_wheel", "filename": f"{package}-{known[package]}-py3-none-any.whl"}]}}
    return look


def test_an_undeclared_harness_proposal_with_a_pypi_release_gets_a_pinned_jailed_draft_for_review(conn, tmp_path):
    row(conn, "harness:acme/coder", kind="candidate", registry="")
    got = intake.settle_undeclared(conn, home=tmp_path, pypi=pypi_of({"coder": "2.4.1"}), today="2026-12-22")
    assert [(r.name, r.settled) for r in got] == [("harness:acme/coder", True)]
    path = tmp_path / drafts.DIR / "coder.yaml"
    assert got[0].drafted == str(path)
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    d = doc["harnesses"][0]
    assert (d["pin"], d["source"], d["cross"], d["runner"]) == ("2.4.1", "https://github.com/acme/coder", False, "external")
    assert d["external"]["env"]["OPENAI_BASE_URL"] == "{api_base}" and d["external"]["env"]["XDG_DATA_HOME"].startswith("{work}/")
    assert any(g.startswith("external.format") for g in doc["review"]) and any(g.startswith("external.argv") for g in doc["review"])
    h = held(conn, "harness:acme/coder")
    assert (h["state"], h["until"], h["reason"]) == ("declined", "declared:acme/coder", reasons.CANDIDATE)
    assert str(path) in h["detail"] and "2.4.1" in h["detail"]


def test_a_draft_cannot_run_until_a_person_fills_what_it_lists_and_then_it_loads():
    d = drafts.declaration("acme/coder", {"package": "coder", "version": "2.4.1"}, "2026-12-22")
    with pytest.raises(ValueError, match="format"):
        harnesses.from_row(d)
    d["external"]["format"] = "gptme-json"
    got = harnesses.from_row(d)
    assert (got.pin, got.cross, got.source) == ("2.4.1", False, "https://github.com/acme/coder")
    assert [g.split(":")[0] for g in drafts.gaps(d)] == ["external.argv", "external.entry"]


def test_a_second_pass_keeps_a_draft_a_person_has_edited(conn, tmp_path):
    d = drafts.declaration("acme/coder", {"package": "coder", "version": "2.4.1"}, "2026-12-22")
    path = drafts.write(tmp_path, d)
    path.write_text("edited", encoding="utf-8")
    assert drafts.write(tmp_path, d) == path and path.read_text(encoding="utf-8") == "edited"


def test_a_harness_proposal_with_no_pypi_release_is_declined_with_that_reason_and_no_draft(conn, tmp_path):
    row(conn, "harness:acme/nopkg", kind="candidate", registry="")
    got = intake.settle_undeclared(conn, home=tmp_path, pypi=pypi_of({}))
    assert got[0].settled and got[0].drafted == "" and not (tmp_path / drafts.DIR).exists()
    assert "no PyPI release links back" in held(conn, "harness:acme/nopkg")["detail"]


def test_a_release_that_is_not_an_exact_version_is_not_pinned(conn, tmp_path):
    row(conn, "harness:acme/coder", kind="candidate", registry="")
    got = intake.settle_undeclared(conn, home=tmp_path, pypi=pypi_of({"coder": "2.4.1rc1"}))
    assert got[0].drafted == "" and held(conn, "harness:acme/coder")["state"] == "declined"


def test_pypi_being_down_leaves_the_rows_for_the_next_pass_and_asks_once(conn, tmp_path):
    asked = []

    def down(package, opener=None):
        asked.append(package)
        raise drafts.Unreachable("offline")

    row(conn, "harness:acme/one", kind="candidate", registry="")
    row(conn, "harness:acme/two", kind="candidate", registry="")
    got = intake.settle_undeclared(conn, home=tmp_path, pypi=down)
    assert not any(r.settled for r in got) and len(asked) == 1
    assert [state(conn, n) for n in ("harness:acme/one", "harness:acme/two")] == ["", ""]


def test_one_pass_asks_about_no_more_than_the_limit(conn, tmp_path):
    for i in range(3):
        row(conn, f"harness:acme/h{i}", kind="candidate", registry="")
    got = intake.settle_undeclared(conn, home=tmp_path, pypi=pypi_of({}), limit=2)
    assert sum(r.settled for r in got) == 2


def test_a_missing_project_and_a_dead_index_are_told_apart():
    def opener(code):
        def go(url, timeout=0):
            raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))
        return go

    assert drafts.pypi_json("nothing", opener=opener(404)) is None
    with pytest.raises(drafts.Unreachable):
        drafts.pypi_json("nothing", opener=opener(503))

    def refused(url, timeout=0):
        raise urllib.error.URLError("no route")

    with pytest.raises(drafts.Unreachable):
        drafts.pypi_json("nothing", opener=refused)
    ok = io.BytesIO(json.dumps({"info": {}}).encode())
    ok.__enter__ = lambda self=ok: self
    assert drafts.pypi_json("x", opener=lambda url, timeout=0: ok) == {"info": {}}
