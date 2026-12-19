"""A unit test that runs git against github.com fails at once, not after a network stall. #2492."""
import subprocess

import pytest

from tests.conftest import github_git_argv


@pytest.mark.parametrize("argv", [
    ["git", "clone", "--mirror", "https://github.com/o/r", "x.git"],
    ["git", "fetch", "ssh://git@github.com/o/r.git"],
    ["/usr/bin/git", "clone", "git@github.com:o/r.git"],
])
def test_a_git_remote_on_github_is_refused(argv):
    with pytest.raises(AssertionError, match="github.com"):
        subprocess.run(argv, capture_output=True)


def test_the_repo_mirror_cannot_reach_github():
    from evals import repo
    with pytest.raises(AssertionError, match="github.com"):
        repo.mirror("https://github.com/o/r")


def test_innocent_git_runs_unhindered(tmp_path):
    src = tmp_path / "github.com-notes"
    subprocess.run(["git", "init", "-q", str(src)], check=True, capture_output=True)
    got = subprocess.run(["git", "-C", str(src), "log", "--grep=https://github.com/o/r"], capture_output=True)
    assert got.returncode in (0, 128)
    subprocess.run(["git", "clone", "-q", str(src), str(tmp_path / "copy")], check=True, capture_output=True)
    assert not github_git_argv(["echo", "https://github.com/o/r"])
    assert not github_git_argv(["git", "clone", "https://gitlab.com/o/r"])


@pytest.mark.network
def test_a_network_test_may_name_github(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    argv = ["git", "-C", str(tmp_path), "remote", "add", "origin", "https://github.com/o/r"]
    assert github_git_argv(argv)
    subprocess.run(argv, check=True, capture_output=True)
