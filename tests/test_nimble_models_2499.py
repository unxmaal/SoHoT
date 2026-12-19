"""#2499: merged Nimble checkpoints live on the models volume, the old location is still read, and a checkpoint whose candidate is gone is evicted for room."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import types

import pytest
import shells

from harness import disk, env, fetching, nimble_models, nimble_score, paths
from harness import memory_store as ms
from tests.test_harness_disk import NOW, verdict, world  # noqa: F401
from tests.test_harness_fetching_budget import _seed

ADAPTER = "bespokelabs/Bespoke-Nimble-9B"
REV = "a" * 40


def _plant(root, repo, rev, size=4096):
    d = root / f"{repo.rsplit('/', 1)[-1]}-{rev}"
    d.mkdir(parents=True)
    (d / "model.safetensors").write_bytes(b"x" * size)
    (d / "READY.json").write_text(json.dumps({"model": repo, "revision": rev, "adapter_sha256": "0"}), encoding="utf-8")
    return d


def _legacy(tmp_path):
    return paths.home() / "nimble" / "models"


def test_an_unset_nimble_models_resolves_beside_the_weights_root_not_under_the_home(monkeypatch, tmp_path):
    monkeypatch.delenv("NIMBLE_MODELS", raising=False)
    monkeypatch.delenv("HF_ROOT", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "vol" / "hf"))
    got = nimble_models.models_dir()
    assert got == tmp_path / "vol" / "nimble-models" == env.beside() / "nimble-models"
    assert paths.home() not in got.parents


def test_the_script_prints_the_dir_the_shell_wrapper_exports(monkeypatch, tmp_path):
    monkeypatch.delenv("NIMBLE_MODELS", raising=False)
    monkeypatch.delenv("HF_ROOT", raising=False)
    out = subprocess.run([sys.executable, "-m", "harness.nimble_models"], capture_output=True, text=True, check=True,
                         env={"PATH": "/usr/bin:/bin", "HF_HOME": str(tmp_path / "vol" / "hf"), "PYTHONPATH": str(paths.REPO)},
                         cwd=str(tmp_path))
    assert out.stdout.strip() == str(tmp_path / "vol" / "nimble-models")


def test_an_explicit_nimble_models_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("NIMBLE_MODELS", str(tmp_path / "mine"))
    assert nimble_models.models_dir() == tmp_path / "mine"


def test_a_checkpoint_in_the_old_location_is_still_found(monkeypatch, tmp_path):
    monkeypatch.delenv("NIMBLE_MODELS", raising=False)
    old = _plant(_legacy(tmp_path), ADAPTER, REV)
    assert nimble_models.find(ADAPTER, REV) == old
    new = _plant(nimble_models.models_dir(), ADAPTER, REV)
    assert nimble_models.find(ADAPTER, REV) == new
    assert nimble_models.find(ADAPTER, "b" * 40) is None


def test_the_scorer_uses_an_old_checkpoint_instead_of_merging_again(monkeypatch, tmp_path):
    snap = tmp_path / "snapshots" / REV
    snap.mkdir(parents=True)
    (snap / "adapter_config.json").write_text("{}", encoding="utf-8")
    (snap / "schema_config.json").write_text(json.dumps({"model": "org/base", "revision": "r"}), encoding="utf-8")
    monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=lambda repo, revision=None: str(snap)))
    monkeypatch.setattr(nimble_score, "merge", lambda *a, **k: pytest.fail("merged what was already merged"))
    old = _plant(tmp_path / "old", ADAPTER, REV)
    got = nimble_score.prepare(ADAPTER, REV, str(tmp_path / "new"), legacy=[str(tmp_path / "old")])
    assert got["model_path"] == str(old)
    merged = []
    monkeypatch.setattr(nimble_score, "merge", lambda s, c, out, repo: merged.append(out))
    got = nimble_score.prepare(ADAPTER, REV, str(tmp_path / "new"), legacy=[str(tmp_path / "none")])
    assert merged == [tmp_path / "new" / f"Bespoke-Nimble-9B-{REV}"] and got["model_path"] == str(merged[0])


@pytest.mark.gauntlet("each-half-verified-against-its-own-spec-the-seam-against-nothing", site="env:NIMBLE_MODELS_LEGACY")
@pytest.mark.parametrize("home", [None, "elsewhere"])
def test_the_old_location_the_wrapper_exports_is_the_one_the_harness_and_the_scorer_read(monkeypatch, tmp_path, home):
    lines = [ln for ln in (paths.REPO / "scripts" / "nimble-venv.sh").read_text(encoding="utf-8").splitlines()
             if ln.startswith(("NIMBLE_HOME=", "export NIMBLE_MODELS_LEGACY="))]
    monkeypatch.setenv("LOCALHARNESS_HOME", str(tmp_path))
    monkeypatch.delenv("NIMBLE_HOME", raising=False)
    if home:
        monkeypatch.setenv("NIMBLE_HOME", str(tmp_path / home))
    out = subprocess.run([shells.BASH, "-c", "\n".join([*lines, 'printf %s "$NIMBLE_MODELS_LEGACY"'])], capture_output=True, text=True,
                         check=True, env={**os.environ}).stdout
    assert len(lines) == 2 and out == str(nimble_models.legacy_dir())
    monkeypatch.setenv("NIMBLE_MODELS_LEGACY", out)
    assert nimble_score.parse_args(["--model", "m", "--context", "c", "--schema", "{}", "--out", "o"]).legacy_models == out


def _two(world):  # noqa: F811
    root = nimble_models.models_dir()
    gone = _plant(root, "org/gone-adapter", REV)
    queued = _plant(root, "org/queued-adapter", REV)
    for f in queued.iterdir():
        os.utime(f, (1_000_000_000, 1_000_000_000))
    _seed(world.conn, "org/queued-adapter", 1.0, lane="decide")
    ms.decide(world.conn, "org/queued-adapter", "screened", tier="screen", detail="ran")
    verdict(world.conn, "org/gone-adapter", "measured", tier="measure")
    return gone, queued


def test_merged_checkpoints_are_in_the_inventory_and_count_by_size(world, monkeypatch):  # noqa: F811
    monkeypatch.delenv("NIMBLE_MODELS", raising=False)
    old = _plant(_legacy(world.tmp), "org/old-adapter", REV, size=1000)
    gone, queued = _two(world)
    got = {e.path: e for e in disk.inventory(world.conn, world.hub, world.gguf).entries if e.kind == nimble_models.KIND}
    assert set(got) == {str(old), str(gone), str(queued)}
    assert got[str(queued)].group == disk.QUEUED and got[str(gone)].group == disk.UNKNOWN
    assert got[str(queued)].size >= 4096 and got[str(old)].size >= 1000


def test_make_room_evicts_a_merged_checkpoint_whose_candidate_is_gone_and_keeps_a_queued_ones(world, monkeypatch, capsys):  # noqa: F811
    monkeypatch.delenv("NIMBLE_MODELS", raising=False)
    gone, queued = _two(world)
    world.conn.execute("UPDATE downloads SET finished_at = ?", (NOW - 3600,))
    free = fetching.make_room(world.conn, "org/new", 6000, free=3000, floor=0)
    assert not gone.exists() and queued.exists()
    assert free is not None and free >= 3000 + 4096
    assert "evicted org/gone-adapter" in capsys.readouterr().out
    row = world.conn.execute("SELECT repo, removed_by FROM downloads WHERE path = ?", (str(gone),)).fetchone()
    assert (row["repo"], row["removed_by"]) == ("", disk.MERGED_EVICTED)
    assert fetching.make_room(world.conn, "org/new", 100, free=3000, floor=0) == 3000


def test_an_old_location_checkpoint_is_evicted_too(world, monkeypatch):  # noqa: F811
    monkeypatch.delenv("NIMBLE_MODELS", raising=False)
    old = _plant(_legacy(world.tmp), "org/old-adapter", REV)
    assert [r["path"] for r in disk.make_room(world.conn, 1)] == [str(old)] and not old.exists()


def test_a_checkpoint_a_running_job_names_is_not_evicted(world, monkeypatch):  # noqa: F811
    monkeypatch.delenv("NIMBLE_MODELS", raising=False)
    gone = _plant(nimble_models.models_dir(), "org/gone-adapter", REV)
    monkeypatch.setattr(disk, "busy", lambda conn: ["nimble-score.sh --model org/gone-adapter --out x"])
    assert disk.make_room(world.conn, 1) == [] and gone.exists()
