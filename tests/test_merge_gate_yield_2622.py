"""A merge gate pass gives the cpu slot up after PASS_BUDGET_S, main's tip is still tested, and the queue says what a waiting job is behind. #2622"""
from __future__ import annotations

from harness import merge_gate as mg
from harness import resources
from harness import workqueue as wq
from tests.test_merge_gate_2110 import Suite, _pass, world  # noqa: F401 - the fixture

TREE_S = 100.0


class Timed(Suite):
    """A suite whose every tree takes TREE_S on `now`, the pass's clock."""

    def __init__(self, now: list, **kw):
        super().__init__(**kw)
        self.now = now

    def __call__(self, argv, cwd, env, capture=False):
        if argv[-1] == "precheck":
            self.now[0] += TREE_S
        return super().__call__(argv, cwd, env, capture)


def _heads(rows) -> list:
    return [(r["pr"] or {}).get("number") for r in rows]


def _prs(world, n: int = 3) -> None:
    for k in range(n):
        world["pr"](10 + k, {f"f{k}": "x\n"})


def test_a_pass_that_has_used_its_budget_leaves_the_rest_queued_for_the_next(world, monkeypatch):
    monkeypatch.setattr(mg, "PASS_BUDGET_S", TREE_S + 1)
    _prs(world)
    now = [0.0]
    rows, _ = _pass(world, Timed(now), clock=lambda: now[0], main_only=False)
    assert 1 <= len([r for r in rows if r["pr"]]) < 3
    left = [h for h in mg.opened() if h not in {r["head"] for r in rows}]
    assert left and set(left) <= set(mg.stranded())


def test_a_pass_inside_its_budget_tests_every_tree(world):
    _prs(world)
    now = [0.0]
    rows, _ = _pass(world, Timed(now), clock=lambda: now[0])
    assert sorted(n for n in _heads(rows) if n) == [10, 11, 12] and None in _heads(rows)


def test_main_s_tip_is_tested_though_the_budget_is_spent(world, monkeypatch):
    monkeypatch.setattr(mg, "PASS_BUDGET_S", 0.0)
    _prs(world, 2)
    now = [0.0]
    rows, _ = _pass(world, Timed(now), clock=lambda: now[0])
    assert _heads(rows) == [None]


def test_a_pass_asked_to_run_again_does_not_run_on_past_its_budget(world, monkeypatch):
    monkeypatch.setattr(mg, "PASS_BUDGET_S", TREE_S + 1)
    _prs(world)
    now = [0.0]

    class Asked(Timed):
        def __call__(self, argv, cwd, env, capture=False):
            mg._again_path().touch()
            return super().__call__(argv, cwd, env, capture)

    rows, _ = _pass(world, Asked(now), clock=lambda: now[0])
    assert len(rows) < 4 and len({r["head"] for r in rows}) == len(rows)


def test_the_yield_is_the_default_a_day_cannot_outrun():
    assert 0 < mg.PASS_BUDGET_S <= 6 * 3600


# --- the queue says what a job waits behind ---

def _running(title: str, started_ago: float, now: float) -> dict:
    job = wq.add(["true"], title=title, resource=resources.CPU, requested_by="merge-gate")
    with wq._store() as c:
        c.execute("UPDATE jobs SET state = ?, started_at = ? WHERE id = ?", (wq.RUNNING, now - started_ago, int(job["id"])))
        c.commit()
    return job


def test_a_cpu_job_says_what_holds_the_cpu_slot_and_for_how_long(monkeypatch):
    now = 1_800_000_000.0
    holder = _running("merge gate", 20 * 3600, now)
    waiting = wq.add(["true"], title="discovery retests", resource=resources.CPU)
    assert wq.behind(wq.get(waiting["id"]), now=now) == f"merge gate {holder['id']} for 20h"


def test_a_job_whose_class_is_free_waits_behind_nothing():
    now = 1_800_000_000.0
    _running("merge gate", 3600, now)
    other = wq.add(["true"], title="a gpu job", resource=resources.GPU)
    assert wq.behind(wq.get(other["id"]), now=now) == ""


def test_the_scheduler_writes_what_a_full_class_waits_behind_into_the_job_note():
    now = 1_800_000_000.0
    holder = _running("merge gate", 20 * 3600, now)
    waiting = wq.add(["true"], title="discovery retests", resource=resources.CPU)
    assert wq._startable({"t": (resources.CPU, holder["id"])}, now) is None
    note = wq.get(waiting["id"])["note"]
    assert note == f"waits behind: merge gate {holder['id']} for 20h"


def test_a_running_job_with_no_start_time_is_not_named():
    now = 1_800_000_000.0
    job = _running("merge gate", 3600, now)
    with wq._store() as c:
        c.execute("UPDATE jobs SET started_at = NULL WHERE id = ?", (int(job["id"]),))
        c.commit()
    waiting = wq.add(["true"], title="x", resource=resources.CPU)
    assert wq.behind(wq.get(waiting["id"]), now=now) == ""
