"""A health check or a model listing is not a client using a lane; every other call, new kinds included, is. #2560."""
import time

import pytest

from harness import contention, idle_unload, interactive, residency_trace, usage, watchdog_observe
from harness import memory_store as ms

NOW = time.time()
MODEL = "Ornith-1.5-35B-Q4_K_M"
POLLS = ("/health", "/v1/models", "/model/info")


@pytest.fixture
def conn():
    c = ms.connect()
    yield c
    c.close()


def plant(conn, call_type, at=NOW - 5, purpose="unknown", error="", served="openai/" + MODEL):
    conn.execute("INSERT INTO gateway_requests (at, alias, lane, served, purpose, total_s, call_type, error_class) "
                 "VALUES (?, 'sohot-code', 'code', ?, ?, 1.0, ?, ?)", (at, served, purpose, call_type, error))
    conn.commit()


def test_polling_health_and_models_leaves_the_gate_open(conn):
    for i, kind in enumerate(POLLS * 3):
        plant(conn, kind, at=NOW - 5 - i, error="auth", served="")
    assert contention.served(conn, NOW - contention.IDLE_S)["requests"] == 0
    assert contention.verdict(conn, NOW, sample=lambda: type("S", (), {"level": "normal", "alarming": False})())["open"]


@pytest.mark.parametrize("kind", ["acompletion", "anthropic_messages", "/v1/chat/completions", "aembedding",
                                  "/v1/some_new_call", ""])
def test_any_other_call_closes_it(conn, kind):
    plant(conn, kind)
    assert contention.served(conn, NOW - contention.IDLE_S)["requests"] == 1


def test_a_failed_completion_still_counts(conn):
    plant(conn, "acompletion", error="Timeout")
    assert contention.served(conn, NOW - contention.IDLE_S)["requests"] == 1


def test_idle_unload_the_watchdog_and_the_lane_demand_ignore_the_polls_too(conn):
    for kind in POLLS:
        plant(conn, kind, purpose="work")
    assert idle_unload.uses(conn, NOW - 60) == {}
    assert watchdog_observe.Probes().last_use(conn, NOW - 60) == {}
    assert interactive.demand(conn, "code", [], NOW)["n"] == 0
    plant(conn, "acompletion", purpose="work")
    assert list(idle_unload.uses(conn, NOW - 60)) == [MODEL]
    assert list(watchdog_observe.Probes().last_use(conn, NOW - 60)) == [MODEL]
    assert interactive.demand(conn, "code", [], NOW)["n"] == 1


def test_the_residency_trace_counts_no_poll_as_a_request(conn):
    for kind in POLLS:
        plant(conn, kind, served="")
    plant(conn, "acompletion")
    rows, left = residency_trace.requests(conn, NOW - 60, NOW)
    assert [r[2] for r in rows] == [MODEL] and left == {"skipped_purpose": 0, "failed": 0, "hosted": 0}


def test_uses_model_is_false_only_for_the_listed_calls():
    assert not any(usage.uses_model(c) for c in usage.NO_MODEL_CALLS)
    assert usage.uses_model("acompletion") and usage.uses_model("") and usage.uses_model(None)
