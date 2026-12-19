"""#2011: discovery must not fill the weights volume, keep declined weights, or block deploys without saying so."""
from __future__ import annotations

import argparse

import pytest

from harness import deploy, disk, downloads, env, fetching, memory
from harness import memory_store as ms
from harness.commands import screen as screen_cmd
from tests.test_env_sh import run_env
from tests.test_harness_disk import DAY, NOW, inv, make_repo, verdict, world  # noqa: F401
from tests.test_harness_fetching_budget import _seed, _sizes, store  # noqa: F401
from tests import fakes

GIB = fetching.GIB


def _fetched(conn, name, path, *, gib=0.0, at=NOW - 10 * DAY):
    rid = downloads.record(conn, name, downloads.HUB, path, proposal=name, at=at)["id"]
    conn.execute("UPDATE downloads SET bytes = ?, finished_at = ? WHERE id = ?", (int(gib * GIB), at, rid))
    conn.commit()
    return rid


def _queued_for_screen(conn, name, lane="code"):
    _seed(conn, name, 1.0, lane=lane)
    ms.decide(conn, name, "queued", tier="screen", detail="waits for memory")


# ---- 1. the screen backlog cap and the deadline -----------------------------------------------------


# ---- 2. the fetch leaves the deploy's floor ---------------------------------------------------------

def test_the_fetch_floor_is_the_deploys_floor_plus_the_margin_read_now(monkeypatch):
    monkeypatch.setenv("HF_MIN_FREE_GB", "20")
    assert fetching.disk_floor() == 20 * GIB + fetching.FLOOR_MARGIN
    monkeypatch.setenv("HF_MIN_FREE_GB", "45")
    assert fetching.disk_floor() == 45 * GIB + fetching.FLOOR_MARGIN


def _listing(sizes):
    return lambda repo: [{"rfilename": n, "size": int(g * GIB)} for n, g in sizes.items()]


def test_a_download_bigger_than_what_inspect_sized_is_refused_at_the_floor(store, monkeypatch):
    monkeypatch.setattr(fetching, "_patterns", lambda *a, **k: ())
    monkeypatch.setattr(fetching, "_chosen", lambda *a, **k: None)
    took = []
    snap = lambda repo_id, allow_patterns=None: took.append(repo_id) or "/x"  # noqa: E731
    files = _listing({f"q{i}.safetensors": 10.0 for i in range(5)})
    with pytest.raises(fetching.NoRoom, match="floor"):
        fetching._download("org/whole", snap, files, None, False, store, True, lane="image",
                           free=56 * GIB, floor=50 * GIB)
    assert took == []
    monkeypatch.setattr(downloads, "snapshot_dir", lambda p: p)
    monkeypatch.setattr(downloads, "landing", lambda *a, **k: __import__("contextlib").nullcontext())
    monkeypatch.setattr(downloads, "finish", lambda *a, **k: None)
    small = _listing({"model.safetensors": 4.0})
    fetching._download("org/small", snap, small, None, False, store, True, lane="image",
                       free=56 * GIB, floor=50 * GIB)
    assert took == ["org/small"]


def test_a_download_refused_for_room_stays_queued_as_a_fact_about_this_disk(store, monkeypatch):
    _seed(store, "org/whole", 6.7)

    def no_room(*a, **k):
        raise fetching.NoRoom("its download would take 50.5 GiB would leave under the 50 GiB floor")
    monkeypatch.setattr(fetching, "download", no_room)
    got = fakes.fetch_queue(store, _sizes(store), limit=5, free=900 * GIB)
    assert [g["ok"] for g in got] == [False]
    row = store.execute("SELECT p.state, v.tier, v.reason FROM proposals p JOIN verdicts v "
                        "ON v.id = p.state_verdict_id WHERE p.name = 'org/whole'").fetchone()
    assert (row["state"], row["tier"], row["reason"]) == ("queued", "fetch", "machine")


# ---- 3. declined weights go after the verdict -------------------------------------------------------

def test_declined_weights_go_at_once_even_with_a_retest_pending(world):
    d = make_repo(world.hub, "org/declined")
    verdict(world.conn, "org/declined", "declined", tier="adopt", at=NOW - 60, retest=True)
    got = disk.clean(inv(world), NOW, world.conn)
    assert [r["repo"] for r in got["rejected"]] == ["org/declined"]
    assert not d.exists()


def test_declined_weights_another_proposal_still_waits_on_stay(world):
    _queued_for_screen(world.conn, "org/shared-q4")
    verdict(world.conn, "org/shared", "declined", tier="screen", at=NOW - 60)
    verdicts = disk.latest_verdicts(world.conn)
    e = disk.Entry("hub", "/x", "org/shared", repo="org/shared",
                   proposal_ids=[verdicts["org/shared"]["pid"], verdicts["org/shared-q4"]["pid"]])
    disk._classify(e, disk.Keepers(), verdicts)
    assert (e.group, e.why) == (disk.QUEUED, "queued at screen")
    e = disk.Entry("hub", "/x", "org/shared", repo="org/shared", proposal_ids=[verdicts["org/shared"]["pid"]])
    disk._classify(e, disk.Keepers(), verdicts)
    assert e.group == disk.REJECTED


def test_weights_the_harness_code_loads_are_kept_even_with_no_row(world):
    d = make_repo(world.hub, "google/owlv2-base-patch16-ensemble", recorded=False)
    e = next(e for e in inv(world).entries if e.path == str(d))
    assert e.unrecorded and e.group == disk.KEEP and "staging detector" in e.why
    assert "facebook/dinov2-small" in disk.owned() and "Cactus-Compute/needle3" in disk.owned()


def _aged(conn, repo, days):
    conn.execute("UPDATE downloads SET finished_at = ? WHERE repo = ?", (NOW - days * DAY, repo))
    conn.commit()


def test_weights_a_candidate_needs_beside_itself_follow_that_candidate(world):
    base = make_repo(world.hub, "Qwen/Qwen2.5-VL-3B-Instruct")
    make_repo(world.hub, "OmniSVG/OmniSVG1.1_4B")
    verdict(world.conn, "OmniSVG/OmniSVG1.1_4B", "declined", tier="screen", at=NOW - 60)
    tok = make_repo(world.hub, "Marvis-AI/marvis-tts-250m-v0.2")
    make_repo(world.hub, "Marvis-AI/marvis-tts-250m-v0.2-MLX-8bit")
    make_repo(world.hub, "Marvis-AI/marvis-tts-250m-v0.2-MLX-4bit")
    verdict(world.conn, "Marvis-AI/marvis-tts-250m-v0.2-MLX-4bit", "broken", tier="screen", at=NOW - 60)
    for user in ("Marvis-AI/marvis-tts-250m-v0.2-MLX-8bit", "Marvis-AI/marvis-tts-250m-v0.2-MLX-4bit"):
        world.conn.execute("UPDATE downloads SET requires = ? WHERE repo = ?", ('["Marvis-AI/marvis-tts-250m-v0.2"]', user))
    world.conn.commit()
    _queued_for_screen(world.conn, "Marvis-AI/marvis-tts-250m-v0.2-MLX-8bit", lane="tts")
    i = inv(world)
    by = {e.path: e for e in i.entries}
    assert by[str(base)].group == disk.REJECTED and "needed by OmniSVG/OmniSVG1.1_4B" in by[str(base)].why
    assert by[str(tok)].group == disk.QUEUED and "needed by Marvis-AI/marvis-tts-250m-v0.2-MLX-8bit" in by[str(tok)].why
    eight = "Marvis-AI/marvis-tts-250m-v0.2-MLX-8bit"
    got = disk.clean(i, NOW, world.conn, keep=[eight])
    assert "Qwen/Qwen2.5-VL-3B-Instruct" in [r["repo"] for r in got["rejected"]] and not base.exists()
    assert tok.exists(), "a test about to run the 8-bit keeps the tokenizer it loads"
    disk.clean(inv(world), NOW, world.conn)
    assert tok.exists(), "what a queued candidate needs stays while it is queued (#2483)"
    disk.clean(inv(world), NOW, world.conn, need=1 << 40, ranks={})
    assert not tok.exists(), "a disk that needs the room evicts it with its user"


def test_weights_with_no_owner_go_past_the_deadline_stamped_and_young_ones_stay(world):
    old = make_repo(world.hub, "org/by-hand-old")
    young = make_repo(world.hub, "org/by-hand-young")
    _aged(world.conn, "org/by-hand-old", disk.UNOWNED_DEADLINE_S / DAY + 1)
    _aged(world.conn, "org/by-hand-young", 1)
    i = inv(world)
    assert {e.group for e in i.entries} == {disk.UNKNOWN}
    got = disk.clean(i, NOW, world.conn)
    assert [r["repo"] for r in got["evicted"]] == ["org/by-hand-old"]
    assert not old.exists() and young.exists()
    row = world.conn.execute("SELECT state, removed_by FROM downloads WHERE repo = 'org/by-hand-old'").fetchone()
    assert (row["state"], row["removed_by"]) == ("removed", disk.UNOWNED)
    assert world.conn.execute("SELECT count(*) AS n FROM proposals WHERE name = 'org/by-hand-old'").fetchone()["n"] == 0


# ---- 5. a refused deploy poll pages once per cause --------------------------------------------------

def _environ(tmp_path, min_gb):
    root = tmp_path / "hf"
    root.mkdir(exist_ok=True)
    return {"HF_HOME": str(root), "HF_MIN_FREE_GB": str(min_gb)}


@pytest.mark.gauntlet("a-copy-whose-key-leaves-out-an-input-or-that-nothing-invalidates", site="harness/deploy.py:refused")
def test_a_deploy_poll_refused_by_env_problem_alerts_once_while_nothing_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(deploy, "_queue", lambda *a, **k: pytest.fail("a refused poll queued a deploy"))
    alerts, said = [], []
    low = _environ(tmp_path, 10 ** 9)
    for _ in range(3):
        got = deploy.poll(environ=low, alert=alerts.append)
        assert got["queued"] is None and got["refused"]["kind"] == env.LOW_SPACE
    assert len(alerts) == 1 and "deploys refused" in alerts[0]
    gone = {"HF_HOME": str(tmp_path / "Volumes" / "Gone" / "hf"), "HF_MIN_FREE_GB": "0"}
    deploy.refused(gone, alerts.append, said.append)
    deploy.refused(gone, alerts.append, said.append)
    assert len(alerts) == 2 and env.NOT_MOUNTED in alerts[1]
    assert deploy.refused(_environ(tmp_path, 0), alerts.append, said.append) is None
    assert len(alerts) == 2 and not deploy._refused_mark().exists()
    assert len(said) == 2 and "no longer refused" in said[1]


@pytest.mark.gauntlet("each-half-verified-against-its-own-spec-the-seam-against-nothing", site="env:HF_MIN_FREE_GB")
def test_env_sh_and_the_deploy_poll_read_the_same_hf_min_free_gb(tmp_path):
    root = tmp_path / "hf"
    root.mkdir()
    for min_gb, refused in ((10 ** 9, True), (0, False)):
        rc, _home, _err = run_env(hf_root=str(root), min_free_gb=str(min_gb))
        kind, _why = env.refusal(str(root), env.min_free_gb({"HF_MIN_FREE_GB": str(min_gb)}), record=False)
        assert (rc != 0, bool(kind)) == (refused, refused)


def test_the_screen_asks_the_one_sizing_question_from_the_listing_before_anything_is_fetched(store, monkeypatch):
    monkeypatch.setattr(memory, "standing_gb", lambda: 14.2)
    _seed(store, "org/27b", 51.7)
    said = memory.held_back(51.7)
    assert "at most 14.2 GiB" in said and memory.held_back(14.0) == ""
    # Not on disk: the listing inspect sized answers, so nothing is downloaded to learn it cannot load. #2015.
    assert memory.check_model("org/27b") == (False, said)
