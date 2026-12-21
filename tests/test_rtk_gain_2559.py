"""rtk_gain runs the subprocess.run in force when it is called, not the one bound when the module first loaded. #2559."""
import subprocess
import sys

import harness
from harness import context_report


def refuse(*a, **k):
    raise RuntimeError(f"a real effect ran: {a[:1]}")


def test_a_module_first_loaded_while_the_effect_is_refused_still_reaches_a_later_stub(monkeypatch):
    with monkeypatch.context() as loading:
        loading.setattr(harness, "context_report", context_report)
        loading.delitem(sys.modules, "harness.context_report", raising=False)
        loading.setattr(subprocess, "run", refuse)
        import harness.context_report as fresh
    calls = []

    def stub(argv, **kw):
        calls.append(argv[:2])
        return subprocess.CompletedProcess(argv, 0, '{"summary": {"total_commands": 3}}', "")
    monkeypatch.setattr(subprocess, "run", stub)
    monkeypatch.setattr(fresh.shutil, "which", lambda name: "/bin/" + name)
    assert fresh.rtk_gain() == {"summary": {"total_commands": 3}} and calls == [["rtk", "gain"]]


def test_a_runner_passed_in_is_used(monkeypatch):
    monkeypatch.setattr(context_report.shutil, "which", lambda name: "/bin/" + name)
    got = context_report.rtk_gain(runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "{}", ""))
    assert got == {}
