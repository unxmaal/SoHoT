"""A unit test that runs git against github.com fails at once, not after a network stall. #2492."""
import subprocess

import pytest

from tests.conftest import github_git_argv


@pytest.mark.parametrize("argv", [
    ["git", "clone", "--mirror", "https://github.com/o/r", "x.git"],
    ["git", "fetch", "ssh://git@github.com/o/r.git"],
    ["/usr/bin/git", "clone", "git@github.com:o/r.git"],
    ["git", "-C", "somewhere", "ls-remote", "https://github.com/o/r"],
    ["git", "--git-dir", "m.git", "fetch", "--prune", "https://github.com/o/r"],
    ["git", "submodule", "update", "https://github.com/o/r"],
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


def _repo(path, url):
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "remote", "add", "origin", url], check=True, capture_output=True)
    return path


def test_configuring_a_github_url_on_a_local_mirror_is_not_network(tmp_path):
    mirror = tmp_path / "github" / "acme" / "x"
    mirror.parent.mkdir(parents=True)
    _repo(mirror, "git@github.com:acme/x.git")
    assert not github_git_argv(["git", "-C", str(mirror), "remote", "add", "up", "git@github.com:acme/x.git"])
    assert not github_git_argv(["git", "-C", str(mirror), "remote", "set-url", "origin", "https://github.com/acme/x"])
    got = subprocess.run(["git", "-C", str(mirror), "remote", "get-url", "origin"], capture_output=True, text=True, check=True)
    assert got.stdout.strip() == "git@github.com:acme/x.git"
    for argv in (["log", "--oneline"], ["show", "HEAD"], ["rev-parse", "--git-dir"], ["remote", "-v"], ["config", "remote.origin.url"]):
        assert not github_git_argv(["git", "-C", str(mirror), *argv])
        subprocess.run(["git", "-C", str(mirror), *argv], capture_output=True)


def test_a_local_path_under_a_github_directory_is_not_a_remote(tmp_path):
    src = _repo(tmp_path / "github" / "acme" / "x", "git@github.com:acme/x.git")
    assert not github_git_argv(["git", "clone", "-q", str(src), str(tmp_path / "copy")])
    assert not github_git_argv(["git", "-C", str(src), "fetch", str(tmp_path / "github" / "acme" / "y")])


def test_a_fetch_of_origin_follows_where_origin_points(tmp_path):
    on_github = _repo(tmp_path / "a", "git@github.com:acme/x.git")
    local = _repo(tmp_path / "b", str(tmp_path / "a"))
    assert github_git_argv(["git", "-C", str(on_github), "fetch"])
    assert github_git_argv(["git", "-C", str(on_github), "fetch", "origin"])
    assert github_git_argv(["git", "-C", str(on_github), "remote", "update"])
    assert not github_git_argv(["git", "-C", str(local), "fetch"])
    assert not github_git_argv(["git", "-C", str(local), "fetch", "origin"])
    assert not github_git_argv(["git", "-C", str(local), "remote", "update"])
    assert github_git_argv(["git", "fetch"], cwd=str(on_github))


def test_a_local_insteadof_makes_a_github_url_local(tmp_path):
    src = _repo(tmp_path / "src", "x")
    rewrite = f"url.{src}.insteadOf=https://github.com/acme/x"
    assert not github_git_argv(["git", "-c", rewrite, "clone", "https://github.com/acme/x", str(tmp_path / "c")])
    assert github_git_argv(["git", "clone", "https://github.com/acme/x", str(tmp_path / "c")])
    cfg = _repo(tmp_path / "w", "https://github.com/acme/x")
    subprocess.run(["git", "-C", str(cfg), "config", f"url.{src}.insteadOf", "https://github.com/acme/x"], check=True, capture_output=True)
    assert not github_git_argv(["git", "-C", str(cfg), "fetch", "origin"])


@pytest.mark.network
def test_a_network_test_may_name_github(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    argv = ["git", "-C", str(tmp_path), "remote", "add", "origin", "https://github.com/o/r"]
    assert github_git_argv(argv)
    subprocess.run(argv, check=True, capture_output=True)
