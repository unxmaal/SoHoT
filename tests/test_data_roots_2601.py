"""Every data root is on one list, every scratch seam redirects every root, and the session deletes nothing outside tmp. #2601."""
from __future__ import annotations

import ast
import re
import uuid
from pathlib import Path

import pytest

from harness import chaos, data_roots, disk, gguf, merge_gate, paths, uv_cache
from tests import delete_guard

REPO = Path(__file__).resolve().parent.parent
SCANNED = ("harness", "evals", "tools")
NAME = re.compile(r"(HF_(HOME|ROOT)|[A-Z][A-Z0-9]*(_[A-Z0-9]+)*_(DIR|ROOT|HOME|CACHE|MODELS|CORPORA|LEGACY))")
SHELL = re.compile(r"(?:\$\{?|\bexport\s+|^\s*)([A-Z][A-Z0-9_]*)(?=[}:=\s\"]|$)", re.M)


def _functions(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def scan(files, base: Path = REPO):
    """(variables named, functions calling beside(), module-level beside() calls) in `files`."""
    names: dict[str, set] = {}
    beside: set[str] = set()
    top: set[str] = set()
    for path in files:
        rel = Path(path).relative_to(base).as_posix()
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and NAME.fullmatch(node.value):
                names.setdefault(node.value, set()).add(rel)
        mod = rel[:-3].replace("/", ".")
        inside = set()
        for fn in _functions(tree):
            for call in ast.walk(fn):
                if isinstance(call, ast.Call) and getattr(call.func, "attr", getattr(call.func, "id", "")) == "beside":
                    beside.add(f"{mod}:{fn.name}")
                    inside.add(id(call))
        for call in ast.walk(tree):
            if isinstance(call, ast.Call) and getattr(call.func, "attr", getattr(call.func, "id", "")) == "beside" \
                    and id(call) not in inside:
                top.add(mod)
    return names, beside, top


def _python():
    return [p for d in SCANNED for p in sorted((REPO / d).rglob("*.py")) if "__pycache__" not in p.parts]


def _shell_names():
    found = set()
    for sh in sorted((REPO / "scripts").glob("*.sh")):
        found |= {m for m in SHELL.findall(sh.read_text(encoding="utf-8")) if NAME.fullmatch(m)}
    return found


def test_every_variable_the_code_reads_as_a_root_is_listed_or_named_not_a_root():
    names, _, _ = scan(_python())
    named = set(names) | _shell_names()
    unlisted = sorted(named - data_roots.all_vars() - set(data_roots.NOT_ROOTS))
    assert not unlisted, f"add each to harness/data_roots.py ROOTS (and VARS), or NOT_ROOTS with why: {unlisted}"


def test_nothing_on_the_list_is_stale():
    names, _, _ = scan(_python())
    named = set(names) | _shell_names()
    assert sorted((data_roots.all_vars() | set(data_roots.NOT_ROOTS)) - named) == []
    assert set(data_roots.VARS) == data_roots.all_vars()
    assert set(data_roots.BASE) <= set(data_roots.VARS)


def test_every_function_that_builds_a_path_beside_the_weights_root_is_a_listed_root():
    _, beside, top = scan(_python())
    listed = {r.resolver for r in data_roots.ROOTS if r.beside}
    assert top == set(), f"beside() called as a module is imported, before a seam can redirect it: {sorted(top)}"
    assert beside - {"harness.env:beside"} == listed


def test_the_census_sees_a_builder_that_is_not_listed(tmp_path):
    (tmp_path / "harness").mkdir()
    fake = tmp_path / "harness" / "loras.py"
    fake.write_text("from harness import env\nROOT = env.beside() / 'x'\n\n\ndef loras_dir():\n"
                    "    return env.beside() / 'loras'\n\n\ndef home():\n    import os\n    return os.environ.get('LORA_HOME')\n",
                    encoding="utf-8")
    names, beside, top = scan([fake], tmp_path)
    assert beside == {"harness.loras:loras_dir"} and top == {"harness.loras"} and set(names) == {"LORA_HOME"}


def test_every_root_resolves_and_every_resolver_exists():
    for root in data_roots.ROOTS:
        assert data_roots.resolve(root) is not None, root.name
        assert set(root.vars) <= set(data_roots.VARS), root.name


def test_disk_inventory_scans_exactly_the_roots_the_list_says_it_scans():
    inv = disk.inventory(None, keep=disk.Keepers())
    got = {Path(inv.hub), Path(inv.gguf), *map(Path, inv.merged)}
    want = {p for r in data_roots.ROOTS if r.scanned for p in data_roots.resolve(r)}
    assert got == want


@pytest.fixture
def poisoned(monkeypatch, tmp_path):
    """Every variable of every root names a place outside any scratch home, as on a machine that has its own."""
    for var in data_roots.VARS:
        monkeypatch.setenv(var, str(tmp_path / "machine" / var))
    return tmp_path


def test_the_conftest_seam_leaves_no_root_outside_the_test_home():
    assert data_roots.outside(paths.home(), "conftest") == []


def test_the_conftest_seam_overrides_what_the_machine_names(poisoned, monkeypatch):
    import conftest
    home = poisoned / "home"
    home.mkdir()
    conftest.point_roots_at(home, monkeypatch)
    assert data_roots.outside(home, "conftest") == []


def test_the_chaos_seam_leaves_no_root_outside_its_scratch_home(poisoned):
    (poisoned / "parent").mkdir()
    with chaos.scratch_home(poisoned / "parent", poisoned / "live") as home:
        assert data_roots.outside(home, "chaos") == []


def test_the_gate_seam_leaves_no_root_outside_its_scratch_home(poisoned, monkeypatch):
    home = poisoned / "gate-home"
    env = merge_gate._env(home)
    for var in data_roots.VARS:
        monkeypatch.setenv(var, env[var])
    assert data_roots.outside(home, "gate") == []
    left = {v for v, (seams, _) in data_roots.EXEMPT.items() if "gate" in seams}
    assert {v for v in data_roots.VARS if env[v] == str(poisoned / "machine" / v)} == left


def test_a_seam_that_forgets_a_root_is_seen(poisoned, monkeypatch):
    env = data_roots.scratch_env(poisoned / "home", "chaos")
    del env["NIMBLE_MODELS"], env["HF_ROOT"]
    for var, value in env.items():
        monkeypatch.setenv(var, value)
    assert {name for name, _ in data_roots.outside(poisoned / "home", "chaos")} >= {"beside", "nimble_models"}


def _probe():
    path = REPO / "tests" / f".guard-probe-{uuid.uuid4().hex}"
    path.mkdir(parents=True)
    (path / "weights.bin").write_bytes(b"0")
    return path


def _clean(path):
    delete_guard.REFUSALS.clear()
    delete_guard.shutil.rmtree.real(path)


def test_rmtree_outside_tmp_raises_and_deletes_nothing():
    probe = _probe()
    try:
        with pytest.raises(delete_guard.DeletedOutsideScratch):
            delete_guard.shutil.rmtree(probe)
        assert (probe / "weights.bin").exists() and delete_guard.REFUSALS
    finally:
        _clean(probe)


def test_rmtree_inside_tmp_still_deletes(tmp_path):
    target = tmp_path / "gone"
    target.mkdir()
    delete_guard.shutil.rmtree(target)
    assert not target.exists() and not delete_guard.REFUSALS


def test_an_eviction_outside_tmp_raises_before_the_disk_check_that_would_have_deleted_it():
    probe = _probe()
    try:
        entry = disk.Entry(kind="hub", path=str(probe), name=probe.name)
        with pytest.raises(delete_guard.DeletedOutsideScratch):
            disk._remove(entry, probe.parent, probe.parent)
        assert (probe / "weights.bin").exists()
    finally:
        _clean(probe)


def test_an_eviction_inside_tmp_still_runs(tmp_path):
    hub = tmp_path / "hub"
    gone = hub / "models--a--b"
    gone.mkdir(parents=True)
    disk._remove(disk.Entry(kind="hub", path=str(gone), name=gone.name), hub, tmp_path / "gguf")
    assert not gone.exists()


def test_a_uv_cache_prune_outside_tmp_raises_but_a_fake_process_is_let_through(tmp_path):
    probe = _probe()
    try:
        with pytest.raises(delete_guard.DeletedOutsideScratch):
            uv_cache.prune_at(probe)
        delete_guard.REFUSALS.clear()
        assert "skipped" in uv_cache.prune_at(probe, popen=lambda *a, **k: (_ for _ in ()).throw(OSError("no uv")))
        assert not delete_guard.REFUSALS
    finally:
        _clean(probe)


def test_setting_a_gguf_aside_from_outside_tmp_raises():
    probe = _probe()
    try:
        with pytest.raises(delete_guard.DeletedOutsideScratch):
            gguf.set_aside(probe / "weights.bin")
        assert (probe / "weights.bin").exists()
    finally:
        _clean(probe)


def test_a_refusal_the_code_under_test_swallowed_is_still_recorded():
    delete_guard.REFUSALS.clear()
    with pytest.raises(delete_guard.DeletedOutsideScratch):
        delete_guard.check(REPO / "nothing-2601", "rmtree")
    assert len(delete_guard.REFUSALS) == 1
    delete_guard.REFUSALS.clear()


def test_every_function_in_disk_that_deletes_is_hooked():
    tree = ast.parse((REPO / "harness" / "disk.py").read_text(encoding="utf-8"))
    deleting = set()
    for fn in _functions(tree):
        for call in ast.walk(fn):
            if isinstance(call, ast.Call) and getattr(call.func, "attr", "") in ("unlink", "rmtree", "remove", "move"):
                deleting.add(fn.name)
    assert deleting == {"_remove", "clear_incomplete"}
    assert getattr(disk._remove, "real", None) and getattr(disk.clear_incomplete, "real", None)


def test_no_harness_module_imports_rmtree_by_name():
    named = []
    for path in sorted((REPO / "harness").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module == "shutil" and any(a.name == "rmtree" for a in node.names):
                named.append(path.name)
    assert named == [], "from shutil import rmtree binds the real one before the guard hooks the module's"


@pytest.mark.gauntlet("each-half-verified-against-its-own-spec-the-seam-against-nothing", site="env:LH_CORPORA")
def test_the_corpora_root_is_one_builder_that_every_corpus_default_reads(tmp_path, monkeypatch):
    from evals import corpora
    from evals.importers import librispeech
    from harness import env
    monkeypatch.delenv("LH_CORPORA", raising=False)
    monkeypatch.delenv("LIBRISPEECH_CACHE", raising=False)
    assert env.corpora() == env.beside() / "corpora"
    monkeypatch.setenv("LH_CORPORA", str(tmp_path / "named"))
    assert env.corpora() == tmp_path / "named"
    assert librispeech.default_cache() == tmp_path / "named" / "librispeech-rows"
    assert corpora.default_root() == tmp_path / "named" / "LibriSpeech"
