"""Each kind of open stop on the status page has a close condition, and meeting it removes the stop. #2274."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness import monitor, needs_you, screen_window, workqueue as wq
from harness import memory_store as ms
from test_needs_you_2134 import NOW, gather, plant_job, with_conn

DAY = 86400.0


def plant(tmp_path, kind, service, description, ago):
    monitor.record({"at": NOW - ago, "kind": kind, "service": service, "event": "", "description": description}, tmp_path)


def open_services(tmp_path):
    return [a["service"] for a in gather(tmp_path)["stops"]["monit"]["open"]]


def deployed(finished_ago):
    def go(conn):
        mid = ms.remember_machine(conn)
        conn.execute("INSERT INTO deploys (sha, machine_id, stage, outcome, started_at, finished_at) VALUES (?,?,?,?,?,?)",
                     ("a" * 40, mid, "deployed", "deployed", NOW - finished_ago - 60, NOW - finished_ago))
        conn.commit()
    with_conn(go)


def test_a_deploy_failure_closes_when_a_later_deploy_succeeds(tmp_path):
    plant(tmp_path, "deploy", "deploy", "deploy of ebe82d846611 failed before the switch", 3600)
    assert open_services(tmp_path) == ["deploy"]
    deployed(finished_ago=7200)
    assert open_services(tmp_path) == ["deploy"]
    deployed(finished_ago=60)
    assert open_services(tmp_path) == []


LINE = "job 1801 (reverify code: X) refused, never started: needs 25.2 GiB"


def test_a_job_refusal_inside_its_window_stays_open(tmp_path):
    plant(tmp_path, "service", "queue", LINE, 3600)
    assert open_services(tmp_path) == ["queue"]


def test_a_job_refusal_closes_when_its_window_passes(tmp_path):
    plant(tmp_path, "service", "queue", LINE, needs_you.STOP_WINDOW_S + 60)
    assert open_services(tmp_path) == []


def test_a_job_refusal_closes_when_the_job_is_no_longer_failed(tmp_path):
    job = plant_job(tmp_path, "failed", title="reverify", note="refused: needs 25 GiB")
    plant(tmp_path, "service", "queue", f"job {job} (reverify) refused, never started: needs 25 GiB", 3600)
    assert open_services(tmp_path) == ["queue"]
    with_conn(lambda c: (c.execute("UPDATE jobs SET state = 'pending' WHERE id = ?", (int(job),)), c.commit()))
    assert open_services(tmp_path) == []


def test_the_interactive_alert_closes_when_a_later_window_restores_cleanly(tmp_path, monkeypatch):
    plant(tmp_path, "service", "interactive", "Qwen did not load back on the interactive server after x", 3600)
    assert open_services(tmp_path) == ["interactive"]
    monkeypatch.setattr(monitor, "alerts_path", lambda home=None: Path(tmp_path) / "monit" / "alerts.jsonl")
    monkeypatch.setattr(monitor, "live_home", lambda home=None: False)
    screen_window._restored(lambda *a: None)
    assert open_services(tmp_path) == []


def test_the_interactive_alert_closes_when_its_window_passes(tmp_path):
    plant(tmp_path, "service", "interactive", "Qwen did not load back on the interactive server after x", needs_you.STOP_WINDOW_S + 60)
    assert open_services(tmp_path) == []


def test_a_clean_window_with_no_open_alert_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(monitor, "alerts_path", lambda home=None: Path(tmp_path) / "monit" / "alerts.jsonl")
    screen_window._restored(lambda *a: None)
    assert monitor.alerts(0, tmp_path) == []


def test_a_resource_stop_is_replaced_by_the_newer_stop_for_the_same_resource(tmp_path):
    plant(tmp_path, "needs-you", "needs-you/monit-system_data", "space free 48.9 GB < 50 GB", 9 * 3600)
    plant(tmp_path, "needs-you", "needs-you/check-system_data", "Check system_data is Resource limit matched", 9 * 3600)
    assert len(open_services(tmp_path)) == 2
    plant(tmp_path, "disk-pause", "system_data", "space free 21.3 GB < 25 GB", 60)
    assert open_services(tmp_path) == ["system_data"]


def test_a_resource_stop_with_no_newer_stop_stays_open(tmp_path):
    plant(tmp_path, "disk-pause", "system_data", "space free 21.3 GB < 25 GB", 9 * 3600)
    plant(tmp_path, "needs-you", "needs-you/monit-system_data", "space free 21.3 GB", 60)
    assert sorted(open_services(tmp_path)) == ["needs-you/monit-system_data", "system_data"]


def test_every_alert_kind_has_a_close_condition():
    assert set(monitor.KINDS) == set(needs_you.CLOSE), "a new alert kind needs a close condition in needs_you.CLOSE"


@pytest.mark.gauntlet("a-closed-table-fronting-an-open-set", site="harness/needs_you.py:SERVICE_CLOSE")
def test_every_service_a_service_alert_names_has_a_close_condition():
    root = Path(__file__).resolve().parents[1] / "harness"
    named = {m.group(1) for f in root.rglob("*.py")
             for m in re.finditer(r'monitor\.alert\(\s*"service",\s*\{\s*"MONIT_SERVICE":\s*"([^"]+)"', f.read_text(encoding="utf-8"))}
    assert named and named <= set(needs_you.SERVICE_CLOSE), sorted(named - set(needs_you.SERVICE_CLOSE))
