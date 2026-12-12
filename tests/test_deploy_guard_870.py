"""The deploy guard: only a main commit whose tree the local gate passed is deployed. #870, #2442."""
import io
import json
import subprocess

import pytest

from harness import deploy_guard as g

SHA = "a" * 40
TREE = "t" * 40


def _git(argv, repo=None):
    out = {"rev-parse": TREE, "log": "plain subject"}[argv[0]]
    return subprocess.CompletedProcess(argv, 0, out + "\n", "")


def fake(statuses, calls=None):
    """A gh over one sha's commit statuses, newest first."""
    def gh(argv):
        if calls is not None:
            calls.append(argv)
        assert argv[0] == "api" and "/statuses" in argv[1], f"asked GitHub for more than the gate status: {argv}"
        return json.dumps(statuses)
    return gh


def gate(state="success", tree=TREE, context=g.GATE):
    return {"context": context, "state": state, "description": g.stamp(tree)}


def check(gh, environ=None):
    err = io.StringIO()
    return g.check(SHA, environ={} if environ is None else environ, gh=gh, err=err, git=_git), err.getvalue()


def test_a_passed_gate_on_this_commits_tree_deploys():
    calls = []
    rc, out = check(fake([gate()], calls))
    assert rc == g.OK and "deploy guard" in out
    assert [c[0] for c in calls] == ["api"]


@pytest.mark.parametrize("state", ["failure", "error"])
def test_a_gate_that_did_not_pass_refuses(state):
    rc, out = check(fake([gate(state)]))
    assert rc == g.REFUSED and "REFUSING" in out


def test_a_pending_gate_refuses_and_says_it_waits_for_the_local_gate():
    rc, out = check(fake([gate("pending")]))
    assert rc == g.REFUSED and "waiting for the local gate" in out


def test_no_gate_status_refuses_and_says_it_waits_for_the_local_gate():
    rc, out = check(fake([]))
    assert rc == g.REFUSED and "waiting for the local gate" in out


@pytest.mark.parametrize("status", [gate(tree="u" * 40), gate(context="check-macos"), gate(context="other")])
def test_a_status_for_another_tree_or_context_is_not_this_commits_verdict(status):
    rc, _ = check(fake([status]))
    assert rc == g.REFUSED


@pytest.mark.parametrize("exc", [g.GhError("gh is not installed or not on PATH"),
                                 g.GhError("gh api failed (rc 4): not logged in")])
def test_no_answer_from_gh_refuses(exc):
    def gh(argv):
        raise exc
    rc, out = check(gh)
    assert rc == g.REFUSED and "cannot read" in out and str(exc) in out


def test_unreadable_gh_output_refuses():
    rc, out = check(lambda argv: "not json")
    assert rc == g.REFUSED and "unreadable" in out


def test_override_deploys_without_asking_and_says_so():
    def gh(argv):
        raise AssertionError("the override must not depend on gh")
    rc, out = check(gh, environ={g.OVERRIDE: "1"})
    assert rc == g.OK and "WARNING" in out and "WITHOUT" in out


def test_override_must_be_exactly_one():
    rc, _ = check(fake([gate("failure")]), environ={g.OVERRIDE: "yes"})
    assert rc == g.REFUSED


def test_missing_gh_binary_is_a_gh_error(monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(g.GhError, match="not installed"):
        g._gh(["run", "list"])
