"""#2266: a worktree whose PR merged or closed, with nothing unpushed and no untracked file outside tmp/, is removed."""
from __future__ import annotations

import pytest

from harness import monitor, worktrees
from tests.test_worktrees_2114 import Repo, git, repo  # noqa: F401  (the fixture)


def test_only_the_merged_clean_one_goes_not_the_one_with_an_untracked_file_nor_the_open_one(repo):
    clean = repo.add("sohot-1", "fix-1", "MERGED")
    loose = repo.add("sohot-2", "fix-2", "MERGED")
    (loose / "notes.txt").write_text("keep me", encoding="utf-8")
    opened = repo.add("sohot-3", "fix-3", "OPEN")
    got = repo.prune()
    assert not clean.exists() and got["sohot-1"].action == worktrees.REMOVE
    assert loose.is_dir() and (loose / "notes.txt").read_text(encoding="utf-8") == "keep me"
    assert got["sohot-2"].action == worktrees.KEEP and "untracked path(s) outside tmp/: notes.txt" in got["sohot-2"].why
    assert opened.is_dir() and got["sohot-3"].action == worktrees.KEEP
    text = "\n".join(worktrees.lines(list(got.values()), True))
    assert f"kept {loose} [fix-2]: 1 untracked path(s) outside tmp/: notes.txt" in text


def test_an_untracked_folder_outside_tmp_keeps_it_and_one_inside_tmp_does_not(repo):
    outside = repo.add("sohot-1", "fix-1", "MERGED")
    (outside / "work").mkdir()
    (outside / "work" / "x").write_text("x", encoding="utf-8")
    inside = repo.add("sohot-2", "fix-2", "MERGED")
    (inside / "tmp").mkdir()
    (inside / "tmp" / "2266").mkdir()
    (inside / "tmp" / "2266" / "x").write_text("x", encoding="utf-8")
    got = repo.prune()
    assert outside.is_dir() and "outside tmp/: work/" in got["sohot-1"].why
    assert not inside.exists() and got["sohot-2"].action == worktrees.REMOVE


def test_a_file_added_after_the_survey_keeps_it(repo, monkeypatch):
    wt = repo.add("sohot-1", "fix-1", "MERGED")
    real = worktrees._dirty

    def then_add(path):
        (path / "late.txt").write_text("late", encoding="utf-8")
        monkeypatch.setattr(worktrees, "_dirty", real)
        return ""

    monkeypatch.setattr(worktrees, "_dirty", then_add)
    got = repo.prune()
    assert wt.is_dir() and got["sohot-1"].action == worktrees.KEEP and "late.txt" in got["sohot-1"].why


def test_a_closed_pr_with_everything_pushed_goes(repo):
    wt = repo.add("sohot-1", "fix-1", "CLOSED")
    got = repo.prune()
    assert not wt.exists() and (got["sohot-1"].action, got["sohot-1"].pr) == (worktrees.REMOVE, 7)
    assert got["sohot-1"].why == "PR #7 closed"
    assert "fix-1" in git(repo.main, "branch", "--list", "fix-1")


def test_a_closed_pr_with_a_commit_nobody_has_keeps_it(repo):
    wt = repo.add("sohot-1", "fix-1", "CLOSED")
    (wt / "b.txt").write_text("more", encoding="utf-8")
    git(wt, "commit", "-q", "-am", "never pushed")
    got = repo.prune()
    assert wt.is_dir() and got["sohot-1"].action == worktrees.KEEP and "unpushed" in got["sohot-1"].why


def test_a_closed_pr_whose_head_a_remote_branch_holds_goes(repo):
    wt = repo.add("sohot-1", "fix-1", "CLOSED")
    (wt / "b.txt").write_text("more", encoding="utf-8")
    git(wt, "commit", "-q", "-am", "pushed after the close")
    git(repo.main, "update-ref", "refs/remotes/origin/fix-1", "fix-1")
    got = repo.prune()
    assert not wt.exists() and got["sohot-1"].action == worktrees.REMOVE


def test_a_closed_pr_beside_an_open_one_keeps_it(repo):
    wt = repo.add("sohot-1", "fix-1")
    sha = git(wt, "rev-parse", "HEAD")
    rows = [{"number": 7, "state": "CLOSED", "headRefOid": sha, "commits": [{"oid": sha}], "mergedAt": None},
            {"number": 9, "state": "OPEN", "headRefOid": sha, "commits": [{"oid": sha}], "mergedAt": None}]
    import json
    (repo.gh / "fix-1.json").write_text(json.dumps(rows), encoding="utf-8")
    assert repo.prune()["sohot-1"].why == "PR #9 is open" and wt.is_dir()


def test_the_du_alert_names_the_models_the_test_database_the_uv_cache_and_the_worktrees(tmp_path):
    names = {n for n, _ in monitor.growers(tmp_path / "home")}
    assert {"runs", "queue", "nimble models", "test postgres", "uv cache", "repo tmp", "agent worktrees"} <= names


def test_a_grower_of_several_folders_is_the_total_of_them_and_skips_the_missing(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        d.mkdir()
        (d / "f").write_bytes(b"x" * 200_000)
    one = {r["name"]: r for r in monitor.du([("a", a), ("both", [a, b, tmp_path / "gone"])], timeout=20)}
    assert one["both"]["kib"] >= 2 * 195 and one["both"]["kib"] > one["a"]["kib"] and one["both"]["why"] == ""
    assert monitor.du([("none", [tmp_path / "gone"])], timeout=1)[0]["why"] == "absent"
