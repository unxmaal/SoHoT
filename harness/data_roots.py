"""Every directory of weights, checkpoints, corpora or tool cache the harness reads or evicts from, and the variables each scratch seam sets for it (#2601)."""
from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from pathlib import Path

SEAMS = ("chaos", "conftest", "gate")

#: Each variable that points a root, and where a scratch home puts it; LOCALHARNESS_HOME is the home itself.
VARS = {
    "LOCALHARNESS_HOME": "",
    "HF_HOME": "hf",
    "HF_ROOT": "hf",
    "LLAMACPP_MODELS_DIR": "gguf",
    "NIMBLE_MODELS": "nimble-models",
    "NIMBLE_HOME": "nimble",
    "NIMBLE_MODELS_LEGACY": "nimble-legacy",
    "DS4_MODELS_DIR": "ds4",
    "H3_MODEL_DIR": "h3",
    "LH_CORPORA": "corpora",
    "LIBRISPEECH_CACHE": "librispeech-cache",
    "KOKORO_DIR": "kokoro",
    "UV_CACHE_DIR": "uv-cache",
}
#: The variables a seam that unsets the rest must still set: every other root falls back to a place under these.
BASE = ("LOCALHARNESS_HOME", "HF_HOME", "UV_CACHE_DIR")
#: var -> (seams that leave it, why).
EXEMPT = {"UV_CACHE_DIR": (("gate",), "the gate's own uv steps run on that cache, which a scratch one would empty")}


@dataclass(frozen=True)
class Root:
    name: str
    vars: tuple[str, ...]
    #: "module:function" that resolves it; empty where the root is the variable's own value (a shell script reads it).
    resolver: str = ""
    evicts: bool = False
    #: disk.inventory scans it for entries.
    scanned: bool = False
    #: The resolver falls back to env.beside() / ... when its variable is unset.
    beside: bool = False


ROOTS = (
    Root("home", ("LOCALHARNESS_HOME",), "harness.paths:home"),
    Root("hub", ("HF_HOME", "HF_ROOT"), "harness.downloads:hub_root", evicts=True, scanned=True),
    Root("beside", ("HF_ROOT", "HF_HOME"), "harness.env:beside"),
    Root("gguf", ("LLAMACPP_MODELS_DIR", "HF_HOME", "HF_ROOT"), "harness.gguf:models_dir", evicts=True, scanned=True),
    Root("nimble_models", ("NIMBLE_MODELS",), "harness.nimble_models:models_dir", evicts=True, scanned=True, beside=True),
    Root("nimble_legacy", ("NIMBLE_HOME",), "harness.nimble_models:legacy_dir", evicts=True, scanned=True),
    Root("nimble_score_legacy", ("NIMBLE_MODELS_LEGACY",)),
    Root("ds4_models", ("DS4_MODELS_DIR",), "harness.ds4:models_dir", beside=True),
    Root("h3_weights", ("H3_MODEL_DIR",), "harness.engines:h3_model_dir", beside=True),
    Root("corpora", ("LH_CORPORA",), "harness.env:corpora", beside=True),
    Root("librispeech_cache", ("LIBRISPEECH_CACHE",), "evals.importers.librispeech:default_cache"),
    Root("kokoro", ("KOKORO_DIR",)),
    Root("uv_cache", ("UV_CACHE_DIR",), "harness.uv_cache:cache_dir", evicts=True),
)

#: Variables the code reads whose name looks like a root and that are not one, each with why.
NOT_ROOTS = {
    "ACESTEP_ROOT": "an engine checkout read for code; no weights or checkpoints are kept or deleted in it",
    "CLAUDE_CONFIG_DIR": "Claude Code transcripts, read only; the test suite points SOH_CLAUDE_PROJECTS elsewhere",
    "DECIDER_HOME": "a venv checkout of the decider engine",
    "DECIDER_ROOT": "a venv checkout of the decider engine",
    "DS4_HOME": "the ds4 engine checkout, code only",
    "EVAL_HOME": "a shell name for the eval home, which LOCALHARNESS_HOME is",
    "FSEVENTSD_RESTART_DAEMON_DIR": "where launchd units are written, not data",
    "HF_HUB_CACHE": "set on a child's environment from downloads.hub_root, never read as a root",
    "HOME_DIR": "a shell name for the user's home",
    "LH_EVAL_HOME": "names the live eval home for the live-home refusal; paths.scratch_env binds it",
    "LH_HOME": "a shell name for LOCALHARNESS_HOME",
    "LH_MACHINE_HOME": "the machine's lock and lease home; paths.scratch_env binds it",
    "LH_SERVING_HOME": "the serving home's logs, read for load times",
    "LLAMACPP_MAX_MODELS": "a count",
    "MAX_MODELS": "a count",
    "NIMBLE_ROOT": "the nimble engine checkout, code only",
    "OMNISVG_HOME": "an engine checkout, code only",
    "PG_HOME": "the test Postgres data under a scratch home",
    "PIP_CACHE_DIR": "set on a child's environment, never read as a root",
    "SERVING_PROBE_DAEMON_DIR": "where launchd units are written, not data",
    "SERVING_PROBE_DIR": "where the serving probe writes its own state",
    "SOH_MEASURE_OWNER_MODELS": "a list of model names",
    "SOHOT_TEST_PG_HOME": "the test Postgres home under a scratch home",
    "USER_HOME": "a shell name for the user's home",
}


def all_vars() -> frozenset[str]:
    """Every variable some root names."""
    return frozenset(v for r in ROOTS for v in r.vars)


def scratch_env(home: Path, seam: str) -> dict[str, str | None]:
    """var -> value a seam's scratch `home` sets; None means the seam unsets it so the root falls back under `home`."""
    from harness import store
    home = Path(home)
    out: dict[str, str | None] = {}
    for var, sub in VARS.items():
        if seam in EXEMPT.get(var, ((), ""))[0]:
            continue
        out[var] = (str(home / sub) if sub else str(home)) if seam != "conftest" or var in BASE else None
    if seam != "conftest":
        # A scratch home's store is its own SQLite file, whatever LOCALHARNESS_STORE named. #1797.
        out[store.BACKEND_ENV] = store.SQLITE
    return out


def apply(env: dict, values: dict[str, str | None]) -> dict:
    """`env` with `values` laid over it, an unset variable removed."""
    for var, value in values.items():
        if value is None:
            env.pop(var, None)
        else:
            env[var] = value
    return env


def resolve(root: Root) -> list[Path]:
    """Where `root` points now, from the current environment."""
    if not root.resolver:
        return [Path(v) for v in (os.environ.get(x) for x in root.vars) if v]
    module, _, name = root.resolver.partition(":")
    got = getattr(importlib.import_module(module), name)()
    return [Path(p) for p in (got if isinstance(got, (list, tuple)) else [got]) if p]


def outside(home: Path, seam: str) -> list[tuple[str, Path]]:
    """(root, path) for every root of this seam that now points outside `home`."""
    home = Path(home).resolve()
    left = {v for v, (seams, _) in EXEMPT.items() if seam in seams}
    bad = []
    for root in ROOTS:
        if set(root.vars) <= left:
            continue
        for p in resolve(root):
            if not p.resolve().is_relative_to(home):
                bad.append((root.name, p))
    return bad
