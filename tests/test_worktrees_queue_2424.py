"""#2424: a merged, clean worktree that a pending or running queue job runs from or names in its argv is kept."""
from __future__ import annotations

from harness import worktrees
from harness import workqueue as wq
from tests.test_worktrees_2114 import Repo, git, repo  # noqa: F401  (the fixture)


def test_a_pending_job_inside_a_merged_clean_tree_keeps_it_and_a_cancelled_one_does_not(repo):
    wt = repo.add("sohot-1", "fix-1", "MERGED")
    job = wq.add(["python", "x.py"], title="repro", cwd=str(wt / "tmp" / "2421"))
    got = repo.prune()
    assert wt.is_dir() and got["sohot-1"].action == worktrees.KEEP
    assert f"queue job {job['id']} (pending)" in got["sohot-1"].why
    wq.cancel(job["id"])
    got = repo.prune()
    assert not wt.exists() and got["sohot-1"].action == worktrees.REMOVE


def test_a_job_naming_a_path_in_its_argv_keeps_it_by_absolute_flag_value_or_relative_path(repo):
    outside = repo.tmp / "elsewhere"
    outside.mkdir()
    a, b, c = (repo.add(f"sohot-{i}", f"fix-{i}", "MERGED") for i in (1, 2, 3))
    wq.add(["python", str(a / "tmp" / "r.py")], cwd=str(outside))
    wq.add(["python", "r.py", f"--out={b}/tmp/o.jsonl"], cwd=str(outside))
    wq.add(["python", f"../{c.name}/tmp/r.py"], cwd=str(outside))
    got = repo.prune()
    assert all(t.is_dir() for t in (a, b, c))
    assert all(got[n].action == worktrees.KEEP and "queue job" in got[n].why for n in ("sohot-1", "sohot-2", "sohot-3"))


def test_a_job_elsewhere_does_not_keep_it(repo):
    wt = repo.add("sohot-1", "fix-1", "MERGED")
    other = repo.add("sohot-2", "fix-2", "OPEN")
    wq.add(["python", "r.py"], cwd=str(other))
    got = repo.prune()
    assert not wt.exists() and got["sohot-1"].action == worktrees.REMOVE


def test_an_unreadable_queue_keeps_every_tree(repo):
    wt = repo.add("sohot-1", "fix-1", "MERGED")

    def broken():
        raise OSError("locked")
    got = repo.prune(queued=broken)
    assert wt.is_dir() and "work queue was not read: locked" in got["sohot-1"].why
