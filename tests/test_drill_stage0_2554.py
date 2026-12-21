"""Stage 0 of the hostile drill frees the eval router's idle copy of a model the interactive server also holds, never the interactive server's and never a busy one. #2554, #2322."""
from __future__ import annotations

import pytest

from harness import drill, drill_live, interactive
from tests.test_hostile_drill_2322 import World, eval_router, make, rec_of  # noqa: F401  (the fixture)

DUP = "dup-model"


@pytest.fixture
def duplicated(eval_router, monkeypatch):  # noqa: F811
    eval_router.states[DUP] = "loaded"
    monkeypatch.setattr(drill_live, "_interactive_resident", lambda: {DUP})
    monkeypatch.setattr(drill_live, "_pinned_stems", lambda: ["pinned-model", DUP])
    from harness import router
    monkeypatch.setattr(router, "protected", lambda conn=None, config=None: {"lane-model", DUP})
    return eval_router


def test_an_idle_router_copy_of_a_model_the_interactive_server_holds_is_unloaded_and_only_it(duplicated):
    got = drill_live.free_idle()
    assert sorted(got) == ["dup-model", "idle-eval"]
    assert {m for _, m in duplicated.posts} == {"dup-model", "idle-eval"}
    assert set(duplicated.bases) == {""}, "every call went to the eval router, none to the interactive server"


def test_a_router_copy_with_a_request_in_flight_is_left_alone(duplicated):
    duplicated.busy = {DUP}
    assert drill_live.free_idle() == ["idle-eval"]


def test_a_router_copy_whose_slots_cannot_be_read_is_left_alone(duplicated, monkeypatch):
    from harness import router
    real = router._get
    monkeypatch.setattr(router, "_get", lambda path, *a, **k: (_ for _ in ()).throw(OSError("down")) if path.startswith("/slots") else real(path, *a, **k))
    assert drill_live.free_idle() == []


def test_a_copy_is_kept_while_the_interactive_server_does_not_hold_it(duplicated, monkeypatch):
    monkeypatch.setattr(drill_live, "_interactive_resident", lambda: set())
    assert drill_live.free_idle() == ["idle-eval"]


def test_a_lane_model_only_the_router_serves_and_a_ready_jobs_model_stay(duplicated):
    drill_live.free_idle()
    assert not {"lane-model", "waiting-model", "pinned-model"} & {m for _, m in duplicated.posts}


def test_the_interactive_server_holds_only_what_its_status_says_is_resident(monkeypatch):
    plan = {"lanes": {"code": {"stem": "a"}, "decide": {"stem": "b"}}}
    monkeypatch.setattr(interactive, "pinned", lambda: plan["lanes"])
    monkeypatch.setattr(interactive, "holds", lambda lane, get=None: {"stem": plan["lanes"][lane]["stem"]} if lane == "code" else None)
    assert drill_live._interactive_resident() == {"a"}


def test_a_refusal_names_the_largest_resident_models_with_their_server_and_size(tmp_path):
    w = World(free=48.0)
    w.outside = 40.0
    held = [{"model": "Big-Q4", "server": "eval router", "gib": 22.3}, {"model": "Big-Q4", "server": "interactive server", "gib": 21.3}]
    d = make(tmp_path, w, holders=lambda: held)
    assert d.run() == 1
    rec = rec_of(d)
    assert "largest resident: Big-Q4 on the eval router 22.3 GiB, Big-Q4 on the interactive server 21.3 GiB" in rec["refusal"]
    assert rec["stages"]["free"]["holders"] == held


def test_a_refusal_stands_when_the_holders_cannot_be_listed(tmp_path):
    w = World(free=48.0)
    w.outside = 40.0

    def boom():
        raise OSError("router down")

    d = make(tmp_path, w, holders=boom)
    assert d.run() == 1
    rec = rec_of(d)
    assert rec["outcome"] == "refused" and "largest resident" not in rec["refusal"]
    assert "OSError" in rec["stages"]["free"]["holders_failed"]


def test_the_live_host_names_holders():
    assert drill_live.live_host().holders is drill_live.holders
    assert drill.Host.__dataclass_fields__["holders"].default() == []
