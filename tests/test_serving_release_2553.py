"""Prune keeps the release the serving home's link names, and the status shows it and how far behind it is. #2553."""
from __future__ import annotations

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
