"""The pii MCP tool serves the lane's adopted model and marks what it finds (#2326)."""
import contextlib
import subprocess

import pytest

mcp_server = pytest.importorskip("harness.mcp_server", reason="needs the `mcp` group: uv run --group mcp pytest")

from harness import exclusive, proc  # noqa: E402

TEXT = "Mail ana@example.com now."


@pytest.fixture
def served(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(mcp_server, "OUTDIR", tmp_path)
    monkeypatch.setattr("harness.adopt.serving_default", lambda lane, fallback: seen.append(lane) or "pii-regex")
    monkeypatch.setattr(exclusive, "held", lambda *a, **k: contextlib.nullcontext())
    return seen


def test_it_runs_the_adopted_spec_and_returns_redacted_text_and_spans(served):
    got = mcp_server.pii(TEXT)
    assert served == ["pii"] and got.spec == "pii-regex"
    assert got.text == "Mail [EMAIL] now."
    assert got.spans == [{"start": 5, "end": 20, "label": "email", "text": "ana@example.com"}]


def test_text_without_personal_data_comes_back_unchanged(served):
    got = mcp_server.pii("Nothing to see.")
    assert got.text == "Nothing to see." and got.spans == []


def test_a_named_model_overrides_the_adopted_one(served):
    with pytest.raises(mcp_server.ToolError, match="unknown engine"):
        mcp_server.pii(TEXT, model="nope:x")
    assert served == []


def _child(monkeypatch, spans, returncode=0):
    def run(argv, **kw):
        if spans is not None:
            open(argv[argv.index("--out") + 1], "w").write(spans)
        return proc.Outcome(returncode=returncode, seconds=0.0, peak_kb=0, stderr="boom")
    monkeypatch.setattr(proc, "run", run)


def test_overlapping_spans_are_not_marked_twice(served, monkeypatch):
    _child(monkeypatch, '{"spans": [[0, 8, "a"], [5, 12, "b"]]}')
    got = mcp_server.pii("abcdefghijkl")
    assert got.text == "[A]ijkl" and len(got.spans) == 2


def test_a_child_that_fails_or_writes_nothing_is_a_tool_error(served, monkeypatch):
    _child(monkeypatch, None, returncode=1)
    with pytest.raises(mcp_server.ToolError, match="boom"):
        mcp_server.pii(TEXT)
    _child(monkeypatch, None)
    with pytest.raises(mcp_server.ToolError, match="exited 0"):
        mcp_server.pii(TEXT)


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired("x", 1), exclusive.WaitExpired("busy")])
def test_a_timeout_or_a_busy_machine_is_a_tool_error(served, monkeypatch, exc):
    def run(*a, **k):
        raise exc
    monkeypatch.setattr(proc, "run", run)
    with pytest.raises(mcp_server.ToolError, match="pii"):
        mcp_server.pii(TEXT)
