"""agent_run: the agent lane's model over a scratch directory with read-only file tools. #2327."""
import contextlib
import json
import time
from types import SimpleNamespace

import pytest

from harness import completion


@pytest.fixture
def srv(tmp_path, monkeypatch):
    mcp_server = pytest.importorskip("harness.mcp_server", reason="needs the `mcp` group: uv run --group mcp pytest")
    monkeypatch.setenv("LOCALHARNESS_HOME", str(tmp_path / "home"))
    where = SimpleNamespace(model="m", base="http://127.0.0.1:1", sampling=None)
    monkeypatch.setattr(mcp_server, "_agent_route", lambda: ("spec", where))
    monkeypatch.setattr(mcp_server, "_agent_serving", lambda where, max_tokens: contextlib.nullcontext({"timeout": 5.0}))
    return mcp_server


def _call(server, **args):
    import anyio
    return anyio.run(lambda: server.SERVER.call_tool("agent_run", args))


def _tool(name, **args):
    return {"id": "c_" + name, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def script(srv, monkeypatch, *replies):
    """The model's replies in order, each a list of tool calls or the final text; returns the messages it was shown."""
    shown, left = [], list(replies)

    def chat(messages, where, tools, timeout):
        shown.append([dict(m) for m in messages])
        reply = left.pop(0)
        message = {"role": "assistant", "content": reply if isinstance(reply, str) else "", **({} if isinstance(reply, str) else {"tool_calls": reply})}
        return completion.Completion(message["content"], {}, [], {}, model="real-model", message=message)
    monkeypatch.setattr(srv, "_agent_chat", chat)
    return shown


def run(srv, **args):
    got = _call(srv, **args)
    return got.structured_content if hasattr(got, "structured_content") else got[1]


def test_the_model_lists_and_reads_the_files_and_the_answer_comes_back_with_the_calls(srv, monkeypatch):
    shown = script(srv, monkeypatch, [_tool("list_files"), _tool("read_file", path="a.txt"), _tool("read_file", path="b.txt")], "42")
    got = run(srv, task="sum them", files={"a.txt": "17", "b.txt": "25"})
    assert got["answer"] == "42" and got["steps"] == 2 and got["model"] == "real-model"
    assert [(t["tool"], t["result"]) for t in got["transcript"]] == [("list_files", "a.txt\nb.txt"), ("read_file", "17"), ("read_file", "25")]
    assert [m["content"] for m in shown[1] if m["role"] == "tool"] == ["a.txt\nb.txt", "17", "25"]


def test_only_the_two_read_only_tools_are_offered(srv, monkeypatch):
    offered = []
    monkeypatch.setattr(srv, "_agent_chat", lambda messages, where, tools, timeout: (offered.extend(t["function"]["name"] for t in tools),
                                                                                     completion.Completion("x", {}, [], {}, model="m", message={"content": "x"}))[1])
    run(srv, task="t", files={})
    assert offered == ["list_files", "read_file"]


@pytest.mark.parametrize("path", ["../secret.txt", "/etc/hosts", "sub/../../secret.txt", "~/x", "a.txt\x00"])
def test_a_path_that_leaves_the_scratch_directory_is_refused_and_the_model_is_told(srv, monkeypatch, path):
    secret = srv._out("agent", "").parent / "secret.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")
    shown = script(srv, monkeypatch, [_tool("read_file", path=path), _tool("list_files", path="..")], "done")
    got = run(srv, task="t", files={"a.txt": "17"})
    assert [t["result"].startswith("refused:") for t in got["transcript"]] == [True, True]
    assert "TOP SECRET" not in json.dumps(got) and "TOP SECRET" not in json.dumps(shown)


def test_a_symlink_in_the_scratch_directory_is_not_followed(srv, monkeypatch, tmp_path):
    secret = tmp_path / "outside.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")
    import os
    orig = srv._agent_tools

    def tools(box):
        os.symlink(secret, box.root / "link.txt")
        return orig(box)
    monkeypatch.setattr(srv, "_agent_tools", tools)
    script(srv, monkeypatch, [_tool("read_file", path="link.txt")], "done")
    got = run(srv, task="t", files={})
    assert got["transcript"][0]["result"].startswith("refused:") and "TOP SECRET" not in json.dumps(got)


@pytest.mark.parametrize("name", ["../evil.txt", "/abs.txt", "a/../../evil.txt"])
def test_a_file_name_that_would_land_outside_the_directory_is_refused_before_the_model_runs(srv, monkeypatch, tmp_path, name):
    shown = script(srv, monkeypatch, "never asked")
    with pytest.raises(Exception, match="files"):
        _call(srv, task="t", files={name: "x"})
    assert not shown and not list((tmp_path / "home").rglob("evil.txt")) and not (tmp_path / "abs.txt").exists()


def test_a_write_tool_is_not_a_tool(srv, monkeypatch):
    script(srv, monkeypatch, [_tool("write_file", path="a.txt", content="x")], "done")
    got = run(srv, task="t", files={"a.txt": "17"})
    assert got["transcript"][0]["result"] == "refused: no such tool: write_file"
    assert next(iter(__import__("pathlib").Path(got["path"]).glob("a.txt"))).read_text(encoding="utf-8") == "17"


def test_a_model_that_never_stops_calling_tools_is_cut_at_the_step_cap(srv, monkeypatch):
    n = []
    monkeypatch.setattr(srv, "_agent_chat", lambda messages, where, tools, timeout: (n.append(1), completion.Completion(
        "", {}, [], {}, model="m", message={"content": "", "tool_calls": [_tool("list_files")]}))[1])
    with pytest.raises(Exception, match="without an answer"):
        _call(srv, task="t", files={})
    assert len(n) == srv.AGENT_STEPS


def test_a_run_past_its_seconds_is_cut_between_steps(srv, monkeypatch):
    monkeypatch.setattr(srv, "AGENT_SECONDS", -1.0)
    script(srv, monkeypatch, [_tool("list_files")], "done")
    with pytest.raises(Exception, match="used its"):
        _call(srv, task="t", files={})


def _waits(srv, monkeypatch, seconds):
    @contextlib.contextmanager
    def serving(where, max_tokens):
        time.sleep(seconds)
        yield {"timeout": 5.0}
    monkeypatch.setattr(srv, "_agent_serving", serving)


def test_a_wait_for_the_serving_turn_does_not_spend_the_runs_seconds(srv, monkeypatch):
    monkeypatch.setattr(srv, "AGENT_SECONDS", 0.2)
    _waits(srv, monkeypatch, 0.4)
    script(srv, monkeypatch, [_tool("read_file", path="a.txt")], "42")
    got = run(srv, task="t", files={"a.txt": "17"})
    assert got["answer"] == "42" and got["steps"] == 2


def test_the_seconds_still_bind_the_models_own_steps_after_a_wait(srv, monkeypatch):
    monkeypatch.setattr(srv, "AGENT_SECONDS", 0.2)
    _waits(srv, monkeypatch, 0.05)

    def chat(messages, where, tools, timeout):
        time.sleep(0.3)
        return completion.Completion("", {}, [], {}, model="m", message={"content": "", "tool_calls": [_tool("list_files")]})
    monkeypatch.setattr(srv, "_agent_chat", chat)
    with pytest.raises(Exception, match="used its"):
        _call(srv, task="t", files={})


def test_a_gateway_failure_is_a_tool_error_not_a_crash(srv, monkeypatch):
    def chat(*a, **k):
        raise completion.CompletionError("gateway unreachable")
    monkeypatch.setattr(srv, "_agent_chat", chat)
    with pytest.raises(Exception, match="unreachable"):
        _call(srv, task="t", files={})
