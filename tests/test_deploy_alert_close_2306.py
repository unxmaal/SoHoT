"""A deploy alert naming a commit closes once that commit, or one built on it, is serving. #2306."""
from __future__ import annotations

import subprocess

from harness import memory_store as ms, monitor, paths
from test_needs_you_2134 import NOW, gather, with_conn

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def commit(repo, name):
    subprocess.run([*GIT, "-C", str(repo), "commit", "-q", "--allow-empty", "-m", name], check=True)
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def serve(tmp_path, monkeypatch, sha, repo):
    link = tmp_path / "deploy-link"
    link.unlink(missing_ok=True)
    link.symlink_to(repo)
    monkeypatch.setattr(paths, "deploy_link", lambda: link)

    def go(conn):
        mid = ms.remember_machine(conn)
        conn.execute("INSERT INTO deploys (sha, machine_id, stage, outcome, release, started_at, finished_at) "
                     "VALUES (?,?,?,?,?,?,?)", (sha, mid, "deployed", "deployed", str(repo), NOW - 7200, NOW - 7100))
        conn.commit()
    with_conn(go)


def open_alerts(tmp_path):
    return [a["service"] for a in gather(tmp_path)["stops"]["monit"]["open"]]


def alert_for(tmp_path, sha):
    line = f"{sha[:12]} was queued to deploy on its PR's check-macos run and main's own run failed: boom"
    monitor.record({"at": NOW - 60, "kind": "deploy", "service": "deploy", "event": "ci failed", "description": line}, tmp_path)


def test_a_deploy_alert_closes_when_its_commit_is_serving(tmp_path, monkeypatch):
    repo = tmp_path / "rel"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    first = commit(repo, "one")
    alert_for(tmp_path, first)
    assert open_alerts(tmp_path) == ["deploy"]
    serve(tmp_path, monkeypatch, first, repo)
    assert open_alerts(tmp_path) == []


def test_a_deploy_alert_closes_when_a_descendant_is_serving(tmp_path, monkeypatch):
    repo = tmp_path / "rel"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    first = commit(repo, "one")
    alert_for(tmp_path, first)
    serve(tmp_path, monkeypatch, commit(repo, "two"), repo)
    assert open_alerts(tmp_path) == []


def test_a_deploy_alert_stays_open_while_an_older_commit_is_serving(tmp_path, monkeypatch):
    repo = tmp_path / "rel"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    first = commit(repo, "one")
    second = commit(repo, "two")
    alert_for(tmp_path, second)
    serve(tmp_path, monkeypatch, first, repo)
    assert open_alerts(tmp_path) == ["deploy"]
