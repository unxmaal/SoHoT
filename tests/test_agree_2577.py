"""A halting check halts on two readings that agree; one bad reading alerts naming both. The census of halting gates is pinned. #2577."""
import ast
import re
import time
import types
from pathlib import Path

import pytest

from harness import agree, contention, pressure, watchdog as wd, workqueue
from harness import memory_store as ms

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_790_000_000.0
LOW, PLENTY = 2.0, 90.0


def sample(level, available):
    return types.SimpleNamespace(level=level, alarming=level is not None and level > pressure.NORMAL,
                                 available_gb=available)


@pytest.fixture
def alerts(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(agree, "send", lambda where, text: sent.append((where, text)))
    monkeypatch.setattr(agree, "_state_path", lambda: tmp_path / agree.STATE)
    monkeypatch.setattr(agree, "_told", {})
    return sent


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def plant(conn, served="openai/m", error="", at=NOW - 5):
    conn.execute("INSERT INTO gateway_requests (at, alias, lane, served, purpose, total_s, call_type, error_class) "
                 "VALUES (?, 'sohot-code', 'code', ?, 'work', 1.0, 'acompletion', ?)", (at, served, error))
    conn.commit()


def test_decide_halts_only_when_both_say_so():
    bad, good, none = (agree.Reading("m", v, str(v)) for v in (True, False, None))
    assert agree.decide("g", bad, bad).halt
    assert not agree.decide("g", bad, good).halt and agree.decide("g", bad, good).disagree
    assert not agree.decide("g", good, bad).halt and agree.decide("g", good, bad).disagree
    assert not agree.decide("g", good, good).halt and not agree.decide("g", none, none).halt
    assert agree.decide("g", bad, none).halt and "unreadable" in agree.decide("g", bad, none).why


def test_a_disagreement_alerts_naming_both_readings_once_per_window(alerts):
    call = agree.memory_pressure(sample(pressure.WARN, PLENTY))
    assert call.disagree and agree.report(call, "the gate", NOW)
    assert not agree.report(call, "the gate", NOW + 60)
    where, text = alerts[0]
    assert where == "the gate" and "level 2" in text and "90.0 GB available" in text
    assert agree.report(call, "the gate", NOW + agree.REALERT_S + 1) and len(alerts) == 2
    assert not agree.report(agree.memory_pressure(sample(pressure.WARN, LOW)), "the gate", NOW + 10 ** 6)


def test_the_alert_is_a_digest_kind_monitor_accepts():
    from harness import alert_policy, monitor
    assert agree.ALERT_KIND in monitor.KINDS and agree.ALERT_KIND in alert_policy.DIGEST_KINDS


def test_vm_stat_available_memory_sums_what_macos_hands_back():
    out = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free: 1000.\nPages inactive: 2000.\n"
           "Pages speculative: 500.\nPages purgeable: 500.\nPages wired down: 9.\n")
    assert pressure.available_gb(out) == round(4000 * 16384 / 1024 ** 3, 2)
    assert pressure.available_gb("") is None


@pytest.mark.parametrize("level,available,opens,alerted", [
    (pressure.WARN, PLENTY, True, True),
    (pressure.NORMAL, LOW, True, True),
    (pressure.WARN, LOW, False, False),
    (pressure.NORMAL, PLENTY, True, False)])
def test_the_contention_gate_halts_on_pressure_only_when_both_readings_agree(conn, alerts, level, available, opens, alerted):
    v = contention.verdict(conn, NOW, sample=lambda: sample(level, available))
    assert v["open"] is opens
    assert bool(alerts) is alerted
    if alerted:
        assert "level" in alerts[0][1] and "GB available" in alerts[0][1]
    if not opens:
        assert "memory pressure level 2" in v["why"]


def test_the_queue_gate_halts_on_pressure_only_when_both_readings_agree(alerts):
    assert workqueue.gate(lambda: sample(pressure.WARN, PLENTY), now=NOW)[0] is True
    assert alerts and alerts[0][0] == "queue gate"
    assert workqueue.gate(lambda: sample(pressure.WARN, LOW), now=NOW)[0] is False


def test_the_contention_gate_closes_for_a_client_only_when_a_request_reached_a_model(conn, alerts):
    calm = lambda: sample(pressure.NORMAL, PLENTY)  # noqa: E731
    plant(conn, served="", error="auth")
    got = contention.verdict(conn, NOW, sample=calm)
    assert got["open"] and alerts and "1 client request(s)" in alerts[0][1] and "0 routed to a model" in alerts[0][1]
    plant(conn)
    got = contention.verdict(conn, NOW, sample=calm)
    assert not got["open"] and "served lanes in use" in got["why"]


def test_an_unreadable_second_reading_leaves_the_first_to_decide(conn, alerts):
    got = contention.verdict(conn, NOW, sample=lambda: sample(pressure.WARN, None))
    assert not got["open"] and not alerts


def _job():
    return wd.Subject("job", "job 0007", "test", pid=5, pgid=5, elapsed_s=600.0)


def _contention_world(requests, reached):
    return wd.World(now=NOW, top=[_job()], gpu="job 0007",
                    contention={"hold": None, "requests": requests, "reached": reached})


def test_the_watchdog_pauses_for_a_client_only_when_a_request_reached_a_model(alerts):
    row = [("sohot-code", NOW - 10)]
    assert wd._contention(_contention_world(row, [])) == []
    assert alerts and "watchdog contention" == alerts[0][0]
    assert len(wd._contention(_contention_world(row, row))) == 1
    assert wd._contention(_contention_world([], [])) == []


def test_swapping_alone_does_not_stop_a_job_and_alerts_but_swapping_with_pressure_does(alerts):
    over = wd.SWAPOUT_MAX_PER_MIN + 1
    world = lambda level: wd.World(now=NOW, top=[_job()], pressure=sample(level, PLENTY), swap_per_min=over)  # noqa: E731
    assert wd._memory(world(pressure.NORMAL)) == []
    assert alerts and "swap-outs per minute" in alerts[0][1] and "level 1" in alerts[0][1]
    assert len(wd._memory(world(pressure.WARN))) == 1


def test_critical_pressure_still_stops_on_its_own(alerts):
    world = wd.World(now=NOW, top=[_job()], pressure=sample(pressure.CRITICAL, PLENTY), swap_per_min=0.0)
    assert len(wd._memory(world)) == 1 and not alerts


def test_sustained_warn_pauses_only_when_available_memory_agrees(alerts):
    def world(available):
        return wd.World(now=NOW, top=[_job()], pressure=sample(pressure.WARN, available), swap_per_min=0.0,
                        warn_samples=wd.WARN_SUSTAINED, served=[])
    assert wd._sustained(world(PLENTY)) is None
    assert alerts and "vm_stat" in alerts[0][1]
    assert wd._sustained(world(LOW)) is not None


def test_the_census_is_complete_and_names_a_second_reading_or_a_reason():
    assert agree.problems() == []


def test_a_gate_with_neither_a_second_reading_nor_a_reason_fails_the_lint(monkeypatch):
    bare = agree.Gate("x:new", "harness/agree.py:decide", "something", agree.SINGLE)
    monkeypatch.setattr(agree, "GATES", (*agree.GATES, bare, agree.Gate("x:new2", "harness/agree.py:decide", "s", agree.CONVERTED)))
    assert len(agree.problems()) == 2


def test_every_halting_watchdog_criterion_is_in_the_census():
    for c in wd.CRITERIA:
        if {c.action, c.escalation} & set(agree.HALTING_ACTIONS):
            assert f"watchdog:{c.id}" in agree.BY_ID, f"watchdog criterion {c.id} halts work: declare it in harness/agree.py GATES"
    for g in agree.GATES:
        if g.id.startswith("watchdog:"):
            assert g.id.split(":", 1)[1] in wd.BY_ID, f"{g.id} names no watchdog criterion"


def test_a_new_halting_criterion_without_a_gate_entry_is_caught(monkeypatch):
    new = wd.Criterion("brand_new", (), wd.NOTIFY, wd.STOP, (), lambda w: [], "x")
    monkeypatch.setattr(wd, "CRITERIA", (*wd.CRITERIA, new))
    assert "watchdog:brand_new" not in agree.BY_ID
    assert any(f"watchdog:{c.id}" not in agree.BY_ID for c in wd.CRITERIA if {c.action, c.escalation} & set(agree.HALTING_ACTIONS))


def _function(where):
    path, name = where.split(":")
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    found = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    assert found, f"{where} is in the census and does not exist"
    return found[0]


def test_every_census_location_exists():
    for g in agree.GATES:
        _function(g.where)


def _closing_returns(fn):
    out = 0
    for n in ast.walk(fn):
        if not isinstance(n, ast.Return) or n.value is None:
            continue
        v = n.value
        if fn.name == "gate" and isinstance(v, ast.Tuple) and isinstance(v.elts[0], ast.Constant) and v.elts[0].value is False:
            out += 1
        if fn.name == "verdict" and isinstance(v, ast.Dict) and None in v.keys and not any(
                isinstance(k, ast.Constant) and k.value == "open" for k in v.keys):
            out += 1
    return out


@pytest.mark.parametrize("where", ["harness/workqueue.py:gate", "harness/contention.py:verdict"])
def test_every_closing_return_of_a_gate_function_is_declared(where):
    declared = sum(g.exits for g in agree.GATES if g.where == where)
    assert _closing_returns(_function(where)) == declared, (
        f"{where} closes in a place the census does not account for: add a Gate to harness/agree.py GATES with its second reading")


def test_only_the_declared_files_write_a_queue_pause_or_pause_all():
    writers = set()
    for path in (ROOT / "harness").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"queue_hold\.text\(|\bpause_all\(", text) and path.name not in ("queue_hold.py",):
            writers.add(path.relative_to(ROOT).as_posix())
    declared = {g.where.split(":")[0] for g in agree.GATES}
    assert writers <= declared | {"harness/queue_pause.py"}, (
        f"{writers - declared - {'harness/queue_pause.py'}} pauses work: declare it in harness/agree.py GATES")


def disagreeing(first="first", second="second"):
    bad, good = agree.Reading(first, True, "bad"), agree.Reading(second, False, "good")
    return agree.decide("g", bad, good)


def silence_memory():
    agree._told.clear()


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/agree.py:_due")
def test_the_alert_window_is_keyed_by_where_both_measures_and_the_clock(alerts, monkeypatch):
    base = disagreeing()
    assert agree.report(base, "here", NOW)
    silence_memory()
    assert not agree.report(base, "here", NOW + 1)
    for other, where in ((disagreeing("other", "second"), "here"), (disagreeing("first", "other"), "here"),
                         (base, "there")):
        silence_memory()
        assert agree.report(other, where, NOW + 2), (other.first.measure, other.second.measure, where)
    silence_memory()
    assert agree.report(base, "here", NOW + agree.REALERT_S)
    monkeypatch.setattr(agree, "REALERT_S", 10.0)
    silence_memory()
    assert agree.report(base, "here", NOW + agree.REALERT_S + 11)


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/agree.py:_due")
def test_a_stored_alert_time_ahead_of_the_clock_does_not_mute_the_alert(alerts, monkeypatch, tmp_path):
    call = disagreeing()
    assert agree.report(call, "here", NOW + 10 * agree.REALERT_S)
    silence_memory()
    assert agree.report(call, "here", NOW)
    assert not agree.report(call, "here", NOW + 1)


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/agree.py:_due")
def test_the_alert_window_is_kept_per_state_home(alerts, monkeypatch, tmp_path):
    from harness import paths
    monkeypatch.undo()
    sent = []
    monkeypatch.setattr(agree, "send", lambda where, text: sent.append(where))
    call = disagreeing()
    for name in ("one", "two"):
        monkeypatch.setattr(agree, "_told", {})
        monkeypatch.setenv(paths.ENV_VAR, str(tmp_path / name))
        assert agree.report(call, "here", NOW)
        assert (tmp_path / name / agree.STATE).exists()
    assert sent == ["here", "here"]
