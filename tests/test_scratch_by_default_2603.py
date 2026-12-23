"""A verb that records a delegation falls into a scratch home off the live release, and keeps the live one on it. #2603."""
import pytest

from harness import cli, paths, store
from harness.commands import delegated as delegated_cmd
from harness.commands import digest as digest_cmd
from harness.commands import local as local_cmd
from tests.conftest import unset

VERBS = {
    "local": ["local", "complete", "hi"],
    "digest": ["digest", "some.log"],
    "delegated": ["delegated", "local-x", "used"],
}


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """The live home is tmp_path/live, this checkout tmp_path/wt, and the deploy link is set by each test."""
    live = tmp_path / "live"
    live.mkdir()
    unset(monkeypatch, paths.ENV_VAR, paths.MACHINE_ENV, paths.MACHINE_FOR_ENV, paths.MACHINE_STORE_ENV, store.BACKEND_ENV)
    monkeypatch.setattr(paths, "DEFAULT_HOME", live)
    monkeypatch.setattr(paths, "REPO", tmp_path / "wt")
    seen = {}

    def reached(a):
        seen["home"] = paths.home()
        return 0

    monkeypatch.setattr(delegated_cmd, "cmd_delegated", reached)
    monkeypatch.setattr(digest_cmd, "cmd_digest", reached)
    monkeypatch.setattr(local_cmd, "cmd_complete", reached)
    return live, seen


def _run(*argv):
    return cli.main(list(argv))


@pytest.mark.parametrize("verb", VERBS)
def test_off_the_live_release_the_verb_takes_a_scratch_home_and_says_so(machine, tmp_path, monkeypatch, capsys, verb):
    live, seen = machine
    monkeypatch.setattr(paths, "deploy_checkout", lambda: tmp_path / "releases" / "7")
    assert _run(*VERBS[verb]) == 0
    assert seen["home"] == (tmp_path / "wt" / "tmp" / "scratch-home").resolve() != live
    err = capsys.readouterr().err
    assert err.count("not the live release") == 1 and "--live-home" in err


def test_the_live_release_keeps_the_live_home(machine, tmp_path, monkeypatch, capsys):
    live, seen = machine
    monkeypatch.setattr(paths, "REPO", tmp_path / "releases" / "7")
    monkeypatch.setattr(paths, "deploy_checkout", lambda: tmp_path / "releases" / "7")
    assert _run(*VERBS["delegated"]) == 0
    assert seen["home"] == live
    assert "scratch" not in capsys.readouterr().err


def test_a_live_release_that_cannot_be_told_is_not_trusted_with_the_live_home(machine, monkeypatch):
    live, seen = machine
    monkeypatch.setattr(paths, "deploy_checkout", lambda: None)
    assert _run(*VERBS["delegated"]) == 0
    assert seen["home"] != live


def test_the_switch_opts_in_to_the_live_home_from_any_checkout(machine, tmp_path, monkeypatch, capsys):
    live, seen = machine
    monkeypatch.setattr(paths, "deploy_checkout", lambda: tmp_path / "releases" / "7")
    assert _run("--live-home", *VERBS["delegated"]) == 0
    assert seen["home"] == live
    assert "scratch" not in capsys.readouterr().err


def test_a_home_the_person_named_and_the_reads_are_left_alone(machine, tmp_path, monkeypatch):
    live, seen = machine
    monkeypatch.setattr(paths, "deploy_checkout", lambda: tmp_path / "releases" / "7")
    assert _run("delegated", "--report") == 0 and seen["home"] == live
    assert _run("delegated", "local-x") == 0 and seen["home"] == live
    named = tmp_path / "mine"
    monkeypatch.setenv(paths.ENV_VAR, str(named))
    assert _run(*VERBS["delegated"]) == 0 and seen["home"] == named.resolve()


def test_every_command_module_that_writes_a_delegation_is_a_verb_that_takes_the_scratch_home():
    import re
    from pathlib import Path
    writes = re.compile(r"delegations\.(ledger|record|tell|new_id|spool)|local_tools|delegated=True|on_behalf")
    found = {p.stem.replace("_", "-") for p in Path(cli.__file__).with_name("commands").glob("*.py")
             if writes.search(p.read_text(encoding="utf-8"))}
    assert found and found <= cli.RECORDS_DELEGATION, found - cli.RECORDS_DELEGATION
