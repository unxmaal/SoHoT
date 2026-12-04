"""layout_scan reads what a push would publish, not whatever sits on this desk's disk. #2314."""
import subprocess

import layout_scan as ls
import pytest


def put(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path):
    subprocess.run(("git", "-C", str(tmp_path), "init", "-q"), check=True)
    put(tmp_path, ".gitignore", "tmp/\n.claude/worktrees/\n")
    put(tmp_path, "harness/__init__.py", "")
    put(tmp_path, "harness/cli.py", "def real(): ...\n")
    subprocess.run(("git", "-C", str(tmp_path), "add", "-f", "harness/cli.py"), check=True)
    return tmp_path


def seen(root):
    return {p.relative_to(root).as_posix() for p in ls.py_files(["harness", "tests", "tmp", ".claude"], root)}


def test_a_new_file_that_is_not_ignored_is_seen(tree):
    put(tree, "harness/fresh.py", "x = 1\n")
    put(tree, "docs.md", "harness.cli.fresh_name\n")
    assert "harness/fresh.py" in seen(tree)
    assert ("harness.cli", "fresh_name") in ls.references(root=tree)


def test_a_file_under_an_ignored_tmp_is_not_seen(tree):
    put(tree, "tmp/2233/before/harness/stale.py", "from harness.cli import gone\n")
    put(tree, "tmp/notes.md", "harness.cli.gone_in_tmp\n")
    assert not {s for s in seen(tree) if s.startswith("tmp/")}
    refs = ls.references(root=tree)
    assert ("harness.cli", "gone") not in refs and ("harness.cli", "gone_in_tmp") not in refs


def test_agent_worktrees_are_not_walked(tree):
    put(tree, ".claude/worktrees/a/harness/other.py", "from harness.cli import elsewhere\n")
    put(tree, ".claude/worktrees/a/README.md", "harness.cli.elsewhere_text\n")
    assert not {s for s in seen(tree) if s.startswith(".claude/")}
    refs = ls.references(root=tree)
    assert ("harness.cli", "elsewhere") not in refs and ("harness.cli", "elsewhere_text") not in refs


def test_a_tracked_file_deleted_from_disk_is_skipped(tree):
    (tree / "harness/cli.py").unlink()
    assert "harness/cli.py" not in seen(tree)
