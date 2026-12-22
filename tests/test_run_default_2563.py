"""A module first imported while subprocess.run is refused keeps no refusal: its run default looks the call up when called. #2563."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

BUILT = {
    "harness/gateway_key.py": lambda mod: mod.Keychain().run,
    "harness/store_service.py": lambda mod: mod.Keychain("role").run,
    "harness/watchdog_hands.py": lambda mod: mod.Hands().run,
}


@pytest.mark.parametrize("rel", sorted(BUILT))
def test_a_module_imported_while_subprocess_run_is_refused_does_not_keep_the_refusal(rel, monkeypatch):
    def refuse(*a, **k):
        raise RuntimeError("a real effect ran")

    monkeypatch.setattr(subprocess, "run", refuse)
    spec = importlib.util.spec_from_file_location(f"probe_2563_{Path(rel).stem}", REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: seen.append(a))
    BUILT[rel](mod)("x")
    assert seen == [("x",)], "the default was bound to the refusal in force at import"
