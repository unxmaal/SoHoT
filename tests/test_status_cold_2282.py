"""#2282: a cold status build takes the repeated store reads, probes, transcript scans and case listings once, with the same output."""
import json
import types

import pytest
from psycopg.pq import TransactionStatus

from harness import ds4, ledger, runs, store, token_flow
from harness import memory_store as ms
from tests.test_token_flow_2031 import SINCE, idle_stream, write
from tests.test_token_flow_prs_2031 import opens


class FakeCursor:
    description = None

    def __init__(self, conn):
        self.conn, self.rowcount = conn, 1

    def execute(self, sql, params=()):
        self.conn.sent.append(sql)

    def fetchall(self):
        return [(len(self.conn.sent),)]

    def fetchone(self):
        return self.fetchall()[0]


class FakeConn:
    def __init__(self):
        self.sent = []
        self.info = types.SimpleNamespace(transaction_status=TransactionStatus.INTRANS)

    def cursor(self):
        return FakeCursor(self)

    def rollback(self):
        pass


@pytest.fixture
def pg(monkeypatch):
    fake = FakeConn()
    return fake, store.PostgresConnection(fake)


def _reads(fake):
    return [s for s in fake.sent if "SAVEPOINT" not in s]


def test_a_read_repeated_in_a_status_build_is_one_round_trip(pg):
    fake, conn = pg
    with store.reads_remembered():
        first = conn.execute("SELECT id FROM machines WHERE fingerprint = ?", ("a",)).fetchall()
        again = conn.execute("SELECT id FROM machines WHERE fingerprint = ?", ("a",)).fetchall()
        other = conn.execute("SELECT id FROM machines WHERE fingerprint = ?", ("b",)).fetchall()
    assert first == again and other != first
    assert len(_reads(fake)) == 2


def test_outside_a_status_build_every_read_goes_to_the_store(pg):
    fake, conn = pg
    for _ in range(3):
        conn.execute("SELECT 1").fetchall()
    assert len(_reads(fake)) == 3


def test_a_write_makes_the_next_read_go_to_the_store(pg):
    fake, conn = pg
    with store.reads_remembered():
        conn.execute("SELECT 1").fetchall()
        conn.execute("UPDATE t SET a = 1")
        conn.execute("SELECT 1").fetchall()
    assert len([s for s in _reads(fake) if s.startswith("SELECT")]) == 2


def test_a_read_in_a_transaction_with_no_write_takes_no_savepoint(pg):
    fake, conn = pg
    conn.execute("SELECT 1")
    assert fake.sent == ["SELECT 1"]
    conn.execute("UPDATE t SET a = 1")
    conn.execute("SELECT 2")
    assert [s for s in fake.sent if s == "SELECT 2"] and any("SAVEPOINT" in s for s in fake.sent[1:])


def test_a_probe_is_taken_once_per_build_and_every_time_outside_one():
    calls = []
    with store.reads_remembered():
        assert [store.remembered("k", lambda: calls.append(1) or len(calls)) for _ in range(3)] == [1, 1, 1]
    assert [store.remembered("k", lambda: calls.append(1) or len(calls)) for _ in range(2)] == [2, 3]


def test_the_runs_store_opens_one_connection_for_a_whole_build(monkeypatch):
    opened = []

    class Conn:
        closed = False

        def close(self):
            self.closed = True
    monkeypatch.setattr(ms, "connect", lambda *a, **k: opened.append(Conn()) or opened[-1])
    with store.reads_remembered():
        for _ in range(4):
            with runs.store():
                pass
        assert len(opened) == 1 and not opened[0].closed
    assert opened[0].closed


def _tokens(files):
    return token_flow.read(files, SINCE)


def _fresh(tmp_path, monkeypatch):
    token_flow._SCANS.clear()
    monkeypatch.setattr(token_flow, "_SCAN_PART", f"fresh-{len(list(tmp_path.iterdir()))}-{id(tmp_path)}")


def test_a_transcript_that_grew_is_read_from_where_it_was_left_and_counts_what_a_full_read_counts(tmp_path, monkeypatch):
    write(tmp_path, "proj/a.jsonl", idle_stream("a", "5m") + opens(1e9, "p1", 7))
    files = sorted(tmp_path.rglob("*.jsonl"))
    _tokens(files)
    write(tmp_path, "proj/a.jsonl", idle_stream("a", "5m") + opens(1e9, "p1", 7) + idle_stream("bb", "5m"))
    token_flow._SCANS.clear()
    seen = []
    real = ledger.usage_lines
    monkeypatch.setattr(ledger, "usage_lines", lambda p, lines, each=None: real(p, seen.append(len(lines)) or lines, each))
    grown = _tokens(files)
    assert seen and seen[0] <= 6
    token_flow._SCANS.clear()
    monkeypatch.setattr(token_flow, "_SCAN_PART", "rescan-from-nothing")
    seen.clear()
    assert _tokens(files) == grown
    assert seen[0] > 6


def test_a_pull_request_opened_in_the_lines_added_is_still_matched_to_its_command(tmp_path, monkeypatch):
    first = idle_stream("a", "5m")
    pair = opens(2e9, "p2", 9)
    write(tmp_path, "proj/a.jsonl", first + pair[:1])
    files = sorted(tmp_path.rglob("*.jsonl"))
    _tokens(files)
    write(tmp_path, "proj/a.jsonl", first + pair)
    token_flow._SCANS.clear()
    grown = _tokens(files)
    token_flow._SCANS.clear()
    monkeypatch.setattr(token_flow, "_SCAN_PART", "rescan-prs")
    assert _tokens(files) == grown
    assert any(r["pr"] for r in grown)


def test_a_transcript_rewritten_to_something_else_is_read_whole(tmp_path, monkeypatch):
    write(tmp_path, "proj/a.jsonl", idle_stream("a", "5m"))
    files = sorted(tmp_path.rglob("*.jsonl"))
    _tokens(files)
    write(tmp_path, "proj/a.jsonl", idle_stream("zz", "1h") + idle_stream("yy", "5m"))
    token_flow._SCANS.clear()
    got = _tokens(files)
    token_flow._SCANS.clear()
    monkeypatch.setattr(token_flow, "_SCAN_PART", "rescan-rewritten")
    assert got == _tokens(files) and len(got) == 8


def test_a_new_transcript_index_leaves_no_old_whole_index_behind(tmp_path):
    from harness import file_index
    file_index.write("transcripts", 1, {"x": 1})
    write(tmp_path, "proj/a.jsonl", idle_stream("a", "5m"))
    token_flow._SCANS.clear()
    _tokens(sorted(tmp_path.rglob("*.jsonl")))
    assert not file_index.file_for("transcripts").exists()


def test_the_case_pad_is_read_from_the_index_when_no_case_file_changed(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.yaml").write_text("id: x\npad_tokens: 4000\n", encoding="utf-8")
    (tmp_path / "a" / "y.yaml").write_text("id: y\npad_tokens: 9000\n", encoding="utf-8")
    first = ds4.prompt_room(tmp_path)
    assert first == 9000 + ds4.STEP_ROOM
    reads = []
    real = type(tmp_path).read_text
    monkeypatch.setattr(type(tmp_path), "read_text", lambda self, *a, **k: reads.append(self.name) or real(self, *a, **k))
    assert ds4.prompt_room(tmp_path) == first and reads == []
    (tmp_path / "a" / "y.yaml").write_text("id: y\npad_tokens: 12000\n", encoding="utf-8")
    assert ds4.prompt_room(tmp_path) == 12000 + ds4.STEP_ROOM and reads == ["y.yaml"]


@pytest.mark.gauntlet("nothing-and-failed-return-the-same-value", site="harness/file_index.py:prune_parts:except")
def test_pruning_parts_of_an_unreadable_index_directory_drops_nothing_and_says_nothing(tmp_path, monkeypatch):
    from harness import file_index
    monkeypatch.setattr(file_index, "file_for", lambda name: tmp_path / "gone" / "x.pickle")
    assert file_index.prune_parts("none", 0) is None
    (tmp_path / "gone").mkdir()
    old = tmp_path / "gone" / "old.pickle"
    old.write_bytes(b"x")
    file_index.prune_parts("none", -1)
    assert not old.exists()
