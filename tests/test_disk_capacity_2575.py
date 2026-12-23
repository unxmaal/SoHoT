"""#2575, #2577: every disk floor judges df and macOS's important-usage capacity together, and halts only when both are under it."""
import re
import subprocess
from collections import namedtuple
from pathlib import Path

import pytest

from harness import chaos, cuts, disk_capacity as dc, env, fetching, monitor, queue_hold, queue_pause, uv_cache, volume

USES_PURGEABLE_READ = True
GIB = 1024 ** 3
Usage = namedtuple("Usage", "total used free")
REAL = {"fetch": fetching.free_bytes, "env": env.free_gb}
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def disk(monkeypatch, tmp_path):
    """df and the important-usage reading, in GiB; important None is a platform with no second reading, "unread" a read that failed."""
    got = {"df": 27.0, "important": 156.0, "swift": 0}
    monkeypatch.setattr(dc.shutil, "disk_usage", lambda p: Usage(1000 * GIB, 0, int(got["df"] * GIB)))

    def read(path, **kw):
        got["swift"] += 1
        if got["important"] == "unread":
            raise dc.Unreadable("swift failed")
        return None if got["important"] is None else int(got["important"] * GIB)
    monkeypatch.setattr(dc, "important_bytes", read)
    monkeypatch.setattr(dc, "REUSE_S", 0.0)
    monkeypatch.setattr(fetching, "free_bytes", REAL["fetch"])
    monkeypatch.setattr(env, "free_gb", REAL["env"])
    got["path"] = str(tmp_path)
    return got


def test_the_incident_reading_counts_the_purgeable_space(disk):
    r = dc.reading(disk["path"])
    assert r["free"] == 156 * GIB and r["df"] == 27 * GIB and r["source"] == "important"
    assert dc.free_gib(disk["path"]) == 156.0


def test_a_full_disk_still_reads_as_df_whatever_macOS_says(disk):
    disk.update(df=4.0, important=130.0)
    assert dc.free_gib(disk["path"]) == 4.0
    assert disk["swift"] == 0


def test_no_second_reading_keeps_df_and_says_so(disk):
    disk["important"] = None
    assert dc.free_gib(disk["path"]) == 27.0
    assert "no second reading" in dc.says(disk["path"])


def test_a_defective_low_second_reading_does_not_lower_the_free_space(disk):
    disk.update(df=60.0, important=3.0)
    assert dc.free_gib(disk["path"]) == 60.0
    assert "disagree" in dc.disagreement(disk["path"], 25) and dc.verdict(disk["path"], 50, 25)[0] == 1


def test_the_purgeable_amount_is_reused_but_df_is_read_each_time(disk, monkeypatch):
    monkeypatch.setattr(dc, "REUSE_S", 600.0)
    assert dc.free_gib(disk["path"]) == 156.0
    disk["df"] = 20.0
    assert dc.free_gib(disk["path"]) == 149.0
    assert disk["swift"] == 1


def _out(code, out):
    return lambda *a, **k: subprocess.CompletedProcess(a, code, out, "")


def _raise(exc):
    def run(*a, **k):
        raise exc
    return run


@pytest.mark.parametrize("platform,run,want", [
    ("linux", lambda *a, **k: pytest.fail("swift run off macOS"), None),
    ("win32", lambda *a, **k: pytest.fail("swift run off macOS"), None),
    ("darwin", _out(0, "168927065756\n"), 168927065756),
])
def test_the_important_usage_read_by_platform(platform, run, want):
    assert dc.important_bytes("/", run=run, platform=platform) == want


@pytest.mark.parametrize("run", [
    _out(1, ""), _out(0, "-1\n"), _out(0, "nonsense\n"),
    _raise(subprocess.TimeoutExpired("swift", 20)), _raise(FileNotFoundError("swift")),
])
def test_a_failed_important_usage_read_is_not_the_none_of_a_platform_without_one(run):
    assert dc.important_bytes("/", run=lambda *a, **k: pytest.fail("swift run off macOS"), platform="linux") is None
    with pytest.raises(dc.Unreadable):
        dc.important_bytes("/", run=run, platform="darwin")


def test_a_failed_read_reaches_the_reading_and_the_line_apart_from_no_second_reading(disk):
    disk["important"] = None
    assert dc.reading(disk["path"])["unread"] is False and "no second reading" in dc.says(disk["path"])
    dc._seen.clear()
    disk["important"] = "unread"
    got = dc.reading(disk["path"])
    assert got["unread"] is True and got["important"] is None and got["free"] == 27 * GIB
    assert "failed" in dc.says(disk["path"]) and "no second reading" not in dc.says(disk["path"])


def test_a_failed_read_is_reused_for_the_reuse_window(disk, monkeypatch):
    monkeypatch.setattr(dc, "REUSE_S", 600.0)
    disk["important"] = "unread"
    dc.reading(disk["path"])
    dc.reading(disk["path"])
    assert disk["swift"] == 1


def test_the_swift_call_reads_the_important_usage_key_of_the_path():
    seen = {}

    def run(argv, **kw):
        seen.update(argv=argv, source=kw["input"])
        return subprocess.CompletedProcess(argv, 0, "5\n", "")
    dc.important_bytes("/x", run=run, platform="darwin")
    assert seen["argv"][-1] == "/x" and "volumeAvailableCapacityForImportantUsageKey" in seen["source"]


@pytest.mark.parametrize("df,important,status,word", [
    (60, 156, 0, "space free"),
    (60, 3, 1, "disagree"),
    (20, 22, 2, "< 25"),
    (27, 40, 1, "disagree"),
    (4, 130, 2, "< 25"),
])
def test_the_monit_verdict(disk, df, important, status, word):
    disk.update(df=df, important=important)
    code, line = dc.verdict(disk["path"], 30, 25)
    assert code == status and word in line
    if status == 1:
        assert f"{df:.1f} GiB free by df" in line and f"{important:.1f} GiB by macOS" in line


def test_one_low_reading_alone_never_pauses(disk):
    for df, imp in ((20, 156), (156, 20), (60, 3), (24, 100)):
        disk.update(df=df, important=imp)
        assert dc.verdict(disk["path"], 50, 25)[0] != 2


def test_the_entry_point_exits_with_the_verdict(disk, capsys):
    disk.update(df=20, important=22)
    assert dc.main([disk["path"], "50", "25"]) == 2
    assert "space free < 25 GB" in capsys.readouterr().out


def test_monit_runs_the_check_as_a_program_not_a_filesystem(tmp_path):
    spec = {"home": str(tmp_path), "scripts": str(REPO / "scripts"), "path": "/usr/bin", "data": "/System/Volumes/Data",
            "models": None, "models_floor_gib": 10, "services": [], "store": None}
    text = monitor.render(spec)
    block = text[text.index("check program system_data"):].split("\n\n")[0]
    assert "monit-disk.sh /System/Volumes/Data" in block and f"{monitor.DISK_ALERT_GIB} {monitor.DISK_PAUSE_GIB}" in block
    assert "if status = 2" in block and "disk-pause" in block and "check filesystem system_data" not in text


def test_the_pause_lift_follows_the_agreed_reading(disk, tmp_path):
    flag = tmp_path / "pause"
    body = queue_hold.text("monit: system_data", None, disk=str(tmp_path))
    flag.write_text(body, encoding="utf-8")
    assert queue_hold.lift([flag]) != [] and not flag.exists()
    flag.write_text(body, encoding="utf-8")
    disk.update(df=27, important=30)
    assert queue_hold.lift([flag]) == [] and flag.exists()
    disk.update(df=27, important=None)
    assert queue_hold.lift([flag]) == [] and flag.exists()


def test_a_lift_on_a_disagreement_names_both_readings(disk, tmp_path):
    flag = tmp_path / "pause"
    flag.write_text(queue_hold.text("monit: system_data", None, disk=str(tmp_path)), encoding="utf-8")
    said = queue_hold.lift([flag])
    assert "27.0 GiB free by df" in said[0] and "156.0 GiB by macOS" in said[0]


def test_free_said_names_both_readings(disk, tmp_path):
    said = queue_hold.free_said(str(tmp_path))
    assert "156.0 GiB free on" in said and "27.0 GiB free by df, 156.0 GiB by macOS" in said


def test_the_client_floor_reads_the_agreed_free_space(disk, tmp_path, monkeypatch):
    from harness import disk_clients
    monkeypatch.setattr(queue_pause, "body", lambda: queue_hold.text("monit", None, disk=str(tmp_path)))
    disk.update(df=1.0, important=100.0)
    assert disk_clients.free() == 1.0
    disk.update(df=1.5, important=1.0)
    assert disk_clients.free() == 1.5


def test_the_fetch_floor_refuses_only_when_both_are_under(disk, tmp_path, monkeypatch):
    monkeypatch.setattr(env, "weights_home", lambda environ=None: tmp_path)
    floor = 30 * GIB
    disk.update(df=27, important=156)
    assert fetching.no_room("m", 10 * GIB, floor=floor) == ""
    disk.update(df=156, important=27)
    assert fetching.no_room("m", 10 * GIB, floor=floor) == ""
    disk.update(df=27, important=35)
    assert "under the 30 GiB floor" in fetching.no_room("m", 10 * GIB, floor=floor)


def test_a_fetch_allowed_on_a_disagreement_records_both_readings(disk, tmp_path, monkeypatch):
    monkeypatch.setattr(env, "weights_home", lambda environ=None: tmp_path)
    seen = []
    monkeypatch.setattr(cuts, "cut", lambda knob, what, **kw: seen.append(what))
    assert fetching.no_room("m", 1 * GIB, floor=30 * GIB) == ""
    assert any("27.0 GiB free by df" in w and "156.0 GiB by macOS" in w for w in seen)
    seen.clear()
    disk.update(df=100, important=156)
    fetching.no_room("m", 1 * GIB, floor=30 * GIB)
    assert not seen


def test_every_reader_judges_the_same_source(disk, tmp_path, monkeypatch):
    monkeypatch.setattr(env, "weights_home", lambda environ=None: tmp_path)
    assert fetching.free_bytes() == fetching.free_bytes(tmp_path) == 156 * GIB
    assert env.free_gb(str(tmp_path)) == 156
    assert volume._free(str(tmp_path)) == 156 * GIB
    assert chaos.DiskFill().free(tmp_path) == 156 * GIB
    assert queue_hold.free_gib(str(tmp_path)) == 156.0


def test_uv_cache_reads_the_free_space_through_the_same_module():
    assert uv_cache.disk_capacity is dc


def test_the_census_names_the_second_reading_per_platform():
    mac, linux = dc.census("darwin"), dc.census("linux")
    assert set(mac) == set(dc.GATES) == set(linux)
    assert all(g["two_readings"] and "important-usage" in g["second"] for g in mac.values())
    assert not any(g["two_readings"] for g in linux.values()) and all("df alone halts" in g["second"] for g in linux.values())


def test_no_disk_gate_reads_df_around_the_census():
    """A new free-space reader must come through disk_capacity, which holds both readings."""
    raw = re.compile(r"shutil\.disk_usage\(|\bstatvfs\(")
    stray = [p.relative_to(REPO).as_posix() for p in (REPO / "harness").rglob("*.py")
             if p.name != "disk_capacity.py" and raw.search(p.read_text(encoding="utf-8"))]
    assert stray == []


def test_the_hard_floor_records_that_it_overrode_the_purgeable_count(disk, monkeypatch):
    seen = []
    monkeypatch.setattr(cuts, "cut", lambda knob, what, **kw: seen.append(knob))
    disk.update(df=4.0, important=130.0)
    assert dc.verdict(disk["path"], 50, 25)[0] == 2 and seen == ["disk_purgeable_floor"]


def test_a_pause_volume_that_is_gone_is_unreadable_not_read_from_its_parent(disk, tmp_path):
    assert queue_hold.free_gib(str(tmp_path / "gone" / "volume")) is None
