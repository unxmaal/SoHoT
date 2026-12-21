"""Prune keeps the release the serving home's link names, and the status shows it and how far behind it is. #2553."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from harness import deploy, paths, serving_release
from harness import workqueue as wq


def _release(root: Path, name: str) -> Path:
    d = root / name
    (d / "scripts").mkdir(parents=True)
    (d / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
    return d


def _point(link: Path, to: Path) -> None:
    link.unlink(missing_ok=True)
    link.symlink_to(to)


@pytest.fixture
def split():
    ev = paths.home()
    sv = ev.with_name(ev.name + "-serving")
    root = ev / "releases"
    old, mid, new = (_release(root, n) for n in ("5-aaa", "6-ccc", "7-bbb"))
    _point(ev / "deploy", new)
    sv.mkdir()
    (sv / "role").write_text("serving\n", encoding="utf-8")
    _point(sv / "deploy", old)
    return type("Split", (), {"ev": ev, "sv": sv, "root": root, "old": old, "mid": mid, "new": new})


def _none_hold(drop):
    return {p: [] for p in drop}


def test_prune_keeps_the_release_the_serving_link_names_though_nothing_runs_from_it(split, monkeypatch):
    monkeypatch.setattr(deploy, "KEEP_RELEASES", 2)
    _release(split.root, "8-ddd")
    _point(split.ev / "deploy", split.root / "8-ddd")
    gone = deploy.prune({split.root / "8-ddd"}, split.root / "8-ddd", room=1, holding=_none_hold)
    assert (split.root / "5-aaa").is_dir() and "5-aaa" not in gone
    assert sorted(p.name for p in split.root.iterdir()) == ["5-aaa", "8-ddd"]


def test_prune_is_unchanged_on_a_machine_without_a_serving_home(split, monkeypatch):
    monkeypatch.setattr(deploy, "KEEP_RELEASES", 2)
    (split.sv / "role").unlink()
    deploy.prune({split.new}, split.new, room=1, holding=_none_hold)
    assert sorted(p.name for p in split.root.iterdir()) == ["7-bbb"]


def test_the_report_names_the_serving_release_and_how_many_releases_it_is_behind(split):
    rep = serving_release.report(split.ev)
    assert (Path(rep["release"]).name, Path(rep["live"]).name, rep["behind"], rep["current"]) == ("5-aaa", "7-bbb", 2, False)
    said = serving_release.line(rep)
    assert "5-aaa" in said and "2 release(s) behind" in said and "7-bbb" in said
    _point(split.sv / "deploy", split.new)
    assert "the release the eval home serves" in serving_release.line(serving_release.report(split.ev))


def test_the_report_is_none_without_a_serving_home(split):
    (split.sv / "role").write_text("scheduler\n", encoding="utf-8")
    assert serving_release.report(split.ev) is None


@pytest.mark.sqlite_store
def test_deploy_status_carries_the_serving_homes_release(split):
    with wq._store() as c:
        got = deploy.status(c)
    assert Path(got["serving_home"]["release"]).name == "5-aaa" and got["serving_home"]["behind"] == 2


def _g(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def real(tmp_path):
    """The layout launchd.sh makes: releases are worktrees of one repo, the eval link names one, the serving `deploy` is its own worktree."""
    src = tmp_path / "src"
    subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
    _g(src, "config", "user.email", "t@example.invalid")
    _g(src, "config", "user.name", "t")
    shas = []
    for n in (1, 2, 3):
        (src / "f").write_text(f"{n}\n", encoding="utf-8")
        _g(src, "add", "f")
        _g(src, "commit", "-q", "-m", f"c{n}")
        shas.append(_g(src, "rev-parse", "HEAD"))
    ev = paths.home()
    sv = ev.with_name(ev.name + "-serving")
    sv.mkdir()
    (sv / "role").write_text("serving\n", encoding="utf-8")
    rels = []
    for n, sha in enumerate(shas, 5):
        rel = ev / "releases" / f"{n}-{sha[:12]}"
        rel.parent.mkdir(exist_ok=True)
        _g(src, "worktree", "add", "-q", "--detach", str(rel), sha)
        rels.append(rel)
    _point(ev / "deploy", rels[2])
    _g(src, "worktree", "add", "-q", "--detach", str(sv / "deploy"), shas[0])
    return type("Real", (), {"src": src, "ev": ev, "sv": sv, "shas": shas, "rels": rels})


def test_a_checkout_is_compared_by_commit_and_says_it_is_a_checkout(real):
    rep = serving_release.report(real.ev)
    assert (rep["layout"], rep["sha"], rep["live_sha"], rep["current"], rep["behind"], rep["behind_commits"]) == (
        "checkout", real.shas[0], real.shas[2], False, None, 2)
    said = serving_release.line(rep)
    assert f"a checkout at {real.shas[0][:12]}" in said and "2 commit(s) behind" in said and "soh deploy serving-update" not in said


def test_a_checkout_on_the_commit_the_eval_home_serves_is_current_though_its_directory_is_not_a_release(real):
    _g(real.sv / "deploy", "checkout", "-q", "--detach", real.shas[2])
    rep = serving_release.report(real.ev)
    assert rep["current"] and rep["behind_commits"] is None and Path(rep["release"]) != Path(rep["live"])
    assert "the commit the eval home serves" in serving_release.line(rep)


def test_a_link_to_a_release_is_compared_by_release_and_a_conversion_reads_the_same(real):
    shutil.rmtree(real.sv / "deploy")
    _g(real.src, "worktree", "prune")
    _point(real.sv / "deploy", real.rels[0])
    rep = serving_release.report(real.ev)
    assert (rep["layout"], rep["behind"], rep["behind_commits"], rep["current"]) == ("link", 2, 2, False)
    assert "5-" in serving_release.line(rep) and "2 release(s) behind" in serving_release.line(rep)
    _point(real.sv / "deploy", real.rels[2])
    assert serving_release.report(real.ev)["current"] and "the release the eval home serves" in serving_release.line(serving_release.report(real.ev))


def test_prune_neither_keeps_for_nor_removes_a_checkout_because_it_is_not_under_releases(real, monkeypatch):
    monkeypatch.setattr(deploy, "KEEP_RELEASES", 2)
    assert serving_release.linked(real.ev) == {real.sv / "deploy"} and not (real.sv / "deploy").is_relative_to(real.ev / "releases")
    deploy.prune({real.rels[2]}, real.rels[2], room=1, holding=_none_hold)
    assert (real.sv / "deploy" / ".git").exists() and sorted(p.name for p in (real.ev / "releases").iterdir()) == [real.rels[2].name]


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/serving_release.py:serving_home:except")
@pytest.mark.parametrize("bad", ["directory", "bytes"])
def test_an_unreadable_role_file_is_not_no_serving_home_and_prune_keeps_every_release(split, monkeypatch, bad):
    (split.sv / "role").unlink()
    if bad == "directory":
        (split.sv / "role").mkdir()
    else:
        (split.sv / "role").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(serving_release.Unreadable):
        serving_release.serving_home(split.ev)
    assert "unknown" in serving_release.line(serving_release.report(split.ev)) and "keeps every release" in serving_release.line(serving_release.report(split.ev))
    monkeypatch.setattr(deploy, "KEEP_RELEASES", 1)
    assert deploy.prune({split.new}, split.new, room=0, holding=_none_hold) == []
    assert sorted(p.name for p in split.root.iterdir()) == ["5-aaa", "6-ccc", "7-bbb"]
    (split.sv / "role").rmdir() if bad == "directory" else (split.sv / "role").unlink()
    assert serving_release.serving_home(split.ev) is None and serving_release.report(split.ev) is None


def test_a_count_git_cannot_make_is_not_the_nothing_to_count_of_an_unknown_sha(real, monkeypatch):
    assert serving_release._commits_behind("", real.rels[2], real.shas[2]) is None
    with pytest.raises(serving_release.CountFailed):
        serving_release._commits_behind("f" * 40, real.rels[2], real.shas[2])
    real_head = serving_release._head
    monkeypatch.setattr(serving_release, "_head", lambda r: "f" * 40 if r.name == "deploy" else real_head(r))
    rep = serving_release.report(real.ev)
    assert rep["behind_commits"] is None and rep["behind_error"]
    assert "could not be counted" in serving_release.line(rep) and "commit(s) behind" not in serving_release.line(rep)
