"""#2483: queued weights are kept, only the files a runner loads are fetched, a ModelScope mirror is checked against Hugging Face and counted apart."""
from __future__ import annotations

import argparse
import hashlib

import pytest

from harness import disk, downloads, egress, fetching, mirror, variants
from harness import memory_store as ms
from harness.commands import store as store_cmd
from tests.test_harness_disk import DAY, NOW, inv, make_repo, world  # noqa: F401
from tests.test_harness_fetching_budget import _seed
from tests.test_variants_947 import _pin_fetch

GIB = fetching.GIB
BLOB = b"weights" * 100
SHA = hashlib.sha256(BLOB).hexdigest()


def _siblings(extra=(), digest=SHA):
    lfs = {"sha256": digest, "size": len(BLOB)} if digest else None
    return [{"rfilename": "model.safetensors", "size": len(BLOB), **({"lfs": lfs} if lfs else {})},
            {"rfilename": "config.json", "size": 10}, {"rfilename": "tokenizer.json", "size": 20}, *extra]


def _mirror_files(sha=SHA, size=len(BLOB), drop=()):
    rows = [("model.safetensors", size, sha), ("config.json", 10, ""), ("tokenizer.json", 20, "")]
    return {"Data": {"Files": [{"Path": n, "Size": s, "Sha256": h, "Type": "blob"} for n, s, h in rows if n not in drop]}}


def _via(listing=None, body=BLOB, asked=None):
    def chunks(repo, path):
        if asked is not None:
            asked.append((repo, path))
        yield body if path == "model.safetensors" else b"x" * (10 if path == "config.json" else 20)
    return mirror.Via(get=lambda url: listing if listing is not None else _mirror_files(), chunks=chunks)


# ---- fetch only what runs ---------------------------------------------------------------------------------

def test_docs_and_media_are_not_fetched_with_the_weights_a_runner_loads():
    sib = _siblings([{"rfilename": "README.md", "size": 5}, {"rfilename": "assets/demo.png", "size": 9_000_000}])
    chosen = variants.pick(variants.runnable(sib))
    assert variants.download_files(sib, chosen) == ["model.safetensors", "config.json", "tokenizer.json"]
    assert variants.download_files(_siblings(), chosen) is None


def test_a_dependency_is_fetched_as_the_one_variant_its_runner_loads_not_the_whole_repo(monkeypatch, tmp_path):
    _pin_fetch(monkeypatch)
    monkeypatch.setattr(egress, "DAY_CAP_BYTES", 1 << 40)
    sib = _siblings([{"rfilename": "README.md", "size": 5}, {"rfilename": "docs/figure.png", "size": 9}])
    asked = []
    fetching.download("org/base", snapshot=lambda repo_id, **kw: asked.append(kw) or str(tmp_path), listing=lambda r: sib,
                      text=False, via=False)
    assert asked == [{"allow_patterns": ["model.safetensors", "config.json", "tokenizer.json"]}]


def test_a_repo_with_several_quants_fetches_one_file(monkeypatch):
    _pin_fetch(monkeypatch)
    from harness import gguf
    sib = [{"rfilename": f"m-{q}.gguf", "size": s} for q, s in (("Q4_K_M", 4 * GIB), ("Q8_0", 8 * GIB), ("f16", 16 * GIB))]
    got = []
    monkeypatch.setattr(gguf, "download", lambda repo, name, **kw: got.append(name) or name)
    fetching.download("org/m-GGUF", snapshot=lambda **kw: pytest.fail(f"whole repo: {kw}"), listing=lambda r: sib,
                      text=True, require_weights=True, via=False)
    assert len(got) == 1 and got[0].endswith(".gguf")


# ---- the mirror ---------------------------------------------------------------------------------------

def test_a_mirror_listing_that_matches_huggingface_is_accepted():
    assert mirror.verify(_siblings(), mirror.files("org/m", _via()), ["model.safetensors", "config.json"]) == ""


@pytest.mark.parametrize("found, why", [
    (_mirror_files(sha="0" * 64), "sha256 differs"),
    (_mirror_files(size=len(BLOB) + 1), "the mirror holds"),
    (_mirror_files(drop=("config.json",)), "not on the mirror"),
])
def test_a_mirror_that_differs_from_the_huggingface_listing_is_refused(found, why):
    got = mirror.verify(_siblings(), mirror.files("org/m", _via(found)), ["model.safetensors", "config.json"])
    assert why in got


def test_weights_with_no_huggingface_digest_are_not_taken_from_the_mirror():
    got = mirror.verify(_siblings(digest=""), mirror.files("org/m", _via()), ["model.safetensors"])
    assert "lists no digest" in got


def test_a_repo_the_mirror_does_not_hold_is_none():
    def absent(url):
        raise mirror.NotFound(url)
    assert mirror.files("org/m", mirror.Via(get=absent)) is None


def test_land_hub_writes_the_hub_layout_and_removes_everything_on_a_digest_mismatch(tmp_path):
    root = tmp_path / "models--org--m"
    snap = mirror.land_hub("org/m", ["model.safetensors", "config.json"], _siblings(), root, _via())
    assert (root / "snapshots").exists() and (tmp_path / "models--org--m" / "refs" / "main").read_text(encoding="utf-8") in snap
    assert (root / "snapshots" / snap.rsplit("/", 1)[1] / "model.safetensors").read_bytes() == BLOB
    bad = tmp_path / "models--org--bad"
    with pytest.raises(mirror.Mismatch, match="sha256"):
        mirror.land_hub("org/m", ["model.safetensors"], _siblings(), bad, _via(body=b"w3ights" * 100))
    assert not any(p.is_file() or p.is_symlink() for p in bad.rglob("*"))


def test_land_file_checks_a_gguf_before_it_is_named(tmp_path):
    sib = [{"rfilename": "m.gguf", "size": len(BLOB), "lfs": {"sha256": SHA, "size": len(BLOB)}}]
    via = mirror.Via(get=None, chunks=lambda r, p: iter([BLOB]))
    assert mirror.land_file("org/m", "m.gguf", sib, tmp_path, via) == str(tmp_path / "m.gguf")
    bad = mirror.Via(get=None, chunks=lambda r, p: iter([b"other" * 140]))
    with pytest.raises(mirror.Mismatch):
        mirror.land_file("org/m", "n.gguf", [{**sib[0], "rfilename": "n.gguf"}], tmp_path, bad)
    assert not (tmp_path / "n.gguf").exists() and not list((tmp_path / ".cache").rglob("*.incomplete"))


def _fetch(world, monkeypatch, via, sib=None):
    _pin_fetch(monkeypatch)
    monkeypatch.setattr(downloads, "landing", lambda *a, **k: __import__("contextlib").nullcontext())
    hf = []

    def snapshot(repo_id, **kw):
        hf.append(repo_id)
        return str(downloads.hub_dir(repo_id) / "snapshots" / "main")
    sib = sib or _siblings()
    where = fetching._download("org/m", snapshot, lambda r: sib, None, False, world.conn, True, lane="image", via=via,
                               free=1000 * GIB, floor=0)
    return where, hf


def test_a_mirrored_fetch_takes_no_hugging_face_egress_and_is_counted_on_the_mirror(world, monkeypatch):
    asked = []
    where, hf = _fetch(world, monkeypatch, _via(asked=asked))
    assert hf == [] and sorted(p for _, p in asked) == ["config.json", "model.safetensors", "tokenizer.json"]
    row = world.conn.execute("SELECT source, bytes FROM downloads WHERE repo = 'org/m'").fetchone()
    assert row["source"] == egress.MIRROR and row["bytes"] > 0
    assert egress.spent(world.conn, egress.DAY_S, source=egress.MIRROR) == row["bytes"]
    assert egress.spent(world.conn, egress.DAY_S) == 0


def test_a_digest_mismatch_refuses_the_mirror_and_the_fetch_falls_back_to_huggingface(world, monkeypatch):
    where, hf = _fetch(world, monkeypatch, _via(body=b"w3ights" * 100))
    assert hf == ["org/m"]
    assert not list(downloads.hub_dir("org/m").rglob("model.safetensors"))
    assert world.conn.execute("SELECT COUNT(*) FROM downloads WHERE source = ?", (egress.MIRROR,)).fetchone()[0] <= 1
    assert egress.spent(world.conn, egress.DAY_S, source=egress.MIRROR) == 0


def test_a_listing_mismatch_never_asks_the_mirror_for_a_byte(world, monkeypatch):
    asked = []
    where, hf = _fetch(world, monkeypatch, _via(_mirror_files(sha="0" * 64), asked=asked))
    assert hf == ["org/m"] and asked == []


def test_a_repo_not_on_the_mirror_is_fetched_from_huggingface(world, monkeypatch):
    def absent(url):
        raise mirror.NotFound(url)
    where, hf = _fetch(world, monkeypatch, mirror.Via(get=absent, chunks=None))
    assert hf == ["org/m"]


def test_the_mirror_has_its_own_budget_and_the_huggingface_day_stop_does_not_stop_it(world, monkeypatch):
    monkeypatch.setattr(egress, "MIRROR_DAY_CAP_BYTES", 10)
    where, hf = _fetch(world, monkeypatch, _via())
    assert hf == ["org/m"]
    monkeypatch.setattr(egress, "MIRROR_DAY_CAP_BYTES", 1 << 40)
    egress.stop("Hugging Face warned of its egress quota")
    assert egress.refusal(world.conn, 1, source=egress.MIRROR) is None
    assert egress.refusal(world.conn, 1).limit == ""


# ---- the ledger ----------------------------------------------------------------------------------------

def _row(conn, repo, source, nbytes, at, removed_by=""):
    conn.execute("INSERT INTO downloads (repo, kind, path, origin, bytes, started_at, source, removed_by, state) "
                 "VALUES (?, 'hub', ?, 'fetch', ?, ?, ?, ?, 'complete')", (repo, f"/p/{repo}/{at}", nbytes, at, source, removed_by))
    conn.commit()


def test_the_ledger_shows_each_days_hugging_face_and_mirror_bytes_and_each_repos_refetches(world):
    for at in (NOW - 2 * DAY, NOW - 3600):
        _row(world.conn, "org/twice", "", 5 * GIB, at)
    _row(world.conn, "org/mirrored", egress.MIRROR, 7 * GIB, NOW - 3600)
    _row(world.conn, "org/evicted", "", GIB, NOW - 3600, removed_by=disk.EVICTED)
    got = egress.ledger(world.conn, 5, NOW)
    today = got["per_day"][-1]
    assert (today["hf"], today["mirror"]) == (6 * GIB, 7 * GIB)
    by = {c["repo"]: c for c in got["per_repo"]}
    assert (by["org/twice"]["fetches"], by["org/twice"]["refetches"], by["org/twice"]["hf"]) == (2, 1, 10 * GIB)
    assert by["org/mirrored"]["mirror"] == 7 * GIB and by["org/mirrored"]["refetches"] == 0
    assert [e["repo"] for e in got["evicted"]] == ["org/evicted"]
    text = egress.table(got)
    assert "org/twice" in text and "1 refetch(es)" in text and "evicted for room" in text


def test_soh_disk_prints_and_emits_the_egress_ledger(world, capsys, monkeypatch):
    _row(world.conn, "org/seen", "", GIB, NOW - 60)
    monkeypatch.setattr("harness.quarantine.sizes", lambda: {})
    monkeypatch.setattr("harness.quarantine.line", lambda held: "")
    import time
    monkeypatch.setattr(time, "time", lambda: NOW)
    rc = store_cmd.cmd_disk(argparse.Namespace(action="", record=False, delete="", yes=False))
    out = capsys.readouterr().out
    assert rc == 0 and "downloads in the last 14 d" in out and "org/seen" in out


# ---- room: the lowest-value queued weights go first, recorded -------------------------------------------

def test_a_fetch_that_would_leave_the_floor_evicts_lowest_value_queued_weights_and_says_so(world, monkeypatch, capsys):
    best = make_repo(world.hub, "org/best", size=4096)
    worst = make_repo(world.hub, "org/worst", size=4096)
    for n in ("org/best", "org/worst"):
        _seed(world.conn, n, 1.0, lane="image")
        ms.decide(world.conn, n, "screened", tier="screen", detail="ran")
    world.conn.execute("UPDATE downloads SET finished_at = ?", (NOW - 3600,))
    world.conn.commit()
    monkeypatch.setattr(disk, "queue_ranks", lambda i, c: {"org/best": 0, "org/worst": 1})
    real = disk.inventory
    keep = disk.keepers(world.conn, gateway_files=[world.gw], typed={"code": "q3-4b"}, adopted={})
    monkeypatch.setattr(disk, "inventory", lambda conn, *a, **k: real(conn, world.hub, world.gguf, keep))
    free = fetching.make_room(world.conn, "org/new", 6000, free=3000, floor=0)
    assert free == 3000 + 4096 and best.exists() and not worst.exists()
    assert "evicted org/worst" in capsys.readouterr().out
    row = world.conn.execute("SELECT removed_by FROM downloads WHERE repo = 'org/worst'").fetchone()
    assert row["removed_by"] == disk.EVICTED
    assert fetching.make_room(world.conn, "org/new", 100, free=3000, floor=0) == 3000


def test_the_mirror_check_refuses_over_its_own_cap(world, monkeypatch):
    monkeypatch.setattr(egress, "MIRROR_DAY_CAP_BYTES", 10)
    with pytest.raises(mirror.Refused, match="download cap"):
        mirror.check("org/m", ["model.safetensors"], _siblings(), world.conn, _via())
    monkeypatch.setattr(egress, "MIRROR_DAY_CAP_BYTES", 1 << 40)
    mirror.check("org/m", ["model.safetensors"], _siblings(), world.conn, _via())


def test_a_measure_fetch_that_needs_room_evicts_queued_weights_before_it_is_refused(world, monkeypatch):
    best = make_repo(world.hub, "org/best", size=4096)
    worst = make_repo(world.hub, "org/worst", size=4096)
    for n in ("org/best", "org/worst"):
        _seed(world.conn, n, 1.0, lane="image")
        ms.decide(world.conn, n, "screened", tier="screen", detail="ran")
    _seed(world.conn, "org/new", 6000 / GIB, lane="image")
    world.conn.execute("UPDATE downloads SET finished_at = ?", (NOW - 3600,))
    world.conn.commit()
    monkeypatch.setattr(disk, "queue_ranks", lambda i, c: {"org/best": 0, "org/worst": 1})
    real = disk.inventory
    keep = disk.keepers(world.conn, gateway_files=[world.gw], typed={"code": "q3-4b"}, adopted={})
    monkeypatch.setattr(disk, "inventory", lambda conn, *a, **k: real(conn, world.hub, world.gguf, keep))
    got = []
    monkeypatch.setattr(fetching, "download", lambda repo, **k: got.append(repo) or "/x")
    monkeypatch.setattr(fetching, "requires", lambda name, conn=None: [])
    assert fetching.ensure(world.conn, "org/new", free=3000, floor=0) == ""
    assert got == ["org/new"] and best.exists() and not worst.exists()


# ---- gauntlet: a run that is not the live deploy never downloads from the mirror -----------------------------

@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="harness/mirror.py:_get_json:urlopen")
@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="harness/mirror.py:_chunks:urlopen")
@pytest.mark.gauntlet("an-effect-reachable-from-a-run-that-is-not-the-live-deploy", site="harness/mirror.py:check:verify")
def test_a_run_that_is_not_the_live_deploy_asks_the_mirror_for_nothing(world, monkeypatch):
    import urllib.request

    def refuse(*a, **k):
        raise AssertionError(f"went to the network: {a}")
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    assert mirror.enabled() is False
    with pytest.raises(mirror.Refused, match="not the live deploy"):
        mirror._get_json("https://example.invalid/x")
    with pytest.raises(mirror.Refused, match="not the live deploy"):
        next(mirror._chunks("org/m", "model.safetensors"))
    with pytest.raises(mirror.Refused, match="did not answer"):
        mirror.check("org/m", ["model.safetensors"], _siblings(), world.conn)
    assert fetching._mirrored(None, "org/m", ["model.safetensors"], _siblings(), world.conn) is False


def test_only_the_deploy_checkout_on_the_live_home_is_live(monkeypatch):
    from harness import paths
    monkeypatch.setattr(paths, "is_live", lambda p: True)
    monkeypatch.setattr(paths, "runs_elsewhere", lambda: None)
    assert mirror.live() and mirror.enabled()
    assert not mirror.enabled({mirror.ENV: "0"})
    monkeypatch.setattr(paths, "runs_elsewhere", lambda: "/deploy")
    assert not mirror.live()
    monkeypatch.setattr(paths, "runs_elsewhere", lambda: None)
    monkeypatch.setattr(paths, "is_live", lambda p: False)
    assert not mirror.live()


@pytest.mark.gauntlet("two-durable-writes-with-no-repair-for-the-gap", site="harness/fetching.py:_land_hub")
def test_a_download_that_dies_between_its_row_and_its_files_is_incomplete_and_the_next_fetch_finishes_it(world, monkeypatch):
    monkeypatch.setattr(downloads, "landing", lambda *a, **k: __import__("contextlib").nullcontext())

    def dies():
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        fetching._land_hub(world.conn, "org/m", 0, egress.HF, dies)
    row = world.conn.execute("SELECT state FROM downloads WHERE repo = 'org/m'").fetchone()
    assert row["state"] == "incomplete"
    root = downloads.hub_dir("org/m")
    where = fetching._land_hub(world.conn, "org/m", 0, egress.HF,
                               lambda: mirror.land_hub("org/m", ["model.safetensors", "config.json"], _siblings(), root, _via()))
    rows = world.conn.execute("SELECT state FROM downloads WHERE repo = 'org/m'").fetchall()
    assert [r["state"] for r in rows] == ["complete"] and where.startswith(str(root))


@pytest.mark.gauntlet("a-shared-store-query-with-no-scope-or-a-scope-with-its-own-idea-of-null", site="harness/egress.py:ledger:downloads")
def test_the_ledger_counts_every_machines_downloads_because_the_quota_is_the_accounts(world):
    world.conn.execute("INSERT INTO machines (id, fingerprint, first_seen, last_seen) VALUES (9001, 'another-machine', 1.0, 1.0)")
    _row(world.conn, "org/here", "", GIB, NOW - 60)
    _row(world.conn, "org/there", "", 2 * GIB, NOW - 60)
    world.conn.execute("UPDATE downloads SET machine_id = 9001 WHERE repo = 'org/there'")
    world.conn.commit()
    got = egress.ledger(world.conn, 1, NOW)
    assert got["per_day"][-1]["hf"] == 3 * GIB
    assert egress.spent(world.conn, egress.DAY_S, NOW) == 3 * GIB
