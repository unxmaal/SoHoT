"""One GGUF file per repo, for llama-server's router. See README, #295."""
from __future__ import annotations

import os
import re
from pathlib import Path

#: First match wins; otherwise the largest file under the ceiling.
PREFERRED = ("q4_k_m", "q4_k_s", "iq4_xs", "q4_0", "q5_k_m", "q5_k_s")
_SPLIT = re.compile(r"-\d{5}-of-\d{5}\.gguf$", re.I)
_PART = re.compile(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", re.I)
#: A single file under this fraction of the smallest split variant is not the model. #438.
STRAY = 16
#: How long a restarted router has to answer before refresh_router says it gave up. #1012.
READY_TIMEOUT_S = 120.0
#: How often a restarted router is asked whether it answers yet. #1012.
READY_POLL_S = 0.5

def models_dir() -> Path:
    """Where llama-server's router reads (scripts/serve-llamacpp.sh)."""
    raw = os.environ.get("LLAMACPP_MODELS_DIR")
    if raw:
        return Path(raw)
    from harness import env
    return env.weights_home() / "gguf"

#: llama.cpp architectures that only draft tokens for another model. #1674.
DRAFTERS = ("dflash", "dspark", "eagle", "medusa", "draft")
#: Where `soh gguf-aux --apply` and a refused fetch move auxiliary GGUFs, beside the models dir. #1674.
QUARANTINE = "quarantine-{day}"
#: The verb that sets auxiliary GGUFs aside, named wherever one is found. #1674.
REPAIR = "soh gguf-aux --apply"


class Auxiliary(ValueError):
    """A GGUF that is not a model llama-server can serve alone. #1674."""


def _header(path) -> tuple[dict, list[str]]:
    """A GGUF's key/values (long arrays None) and tensor names, read without loading weights."""
    from harness.context import _read, _string, _value
    with open(path, "rb") as fh:
        if fh.read(4) != b"GGUF" or _read(fh, "<I") < 2:
            raise ValueError("not a GGUF v2+ file")
        tensors, count = _read(fh, "<Q"), _read(fh, "<Q")
        meta = {}
        for _ in range(count):
            key = _string(fh)
            meta[key] = _value(fh, _read(fh, "<I"))
        names = []
        for _ in range(tensors):
            names.append(_string(fh))
            fh.seek(8 * _read(fh, "<I") + 12, 1)
    return meta, names


def _blocks(ids: set[int], total) -> str:
    shown = ", ".join(map(str, sorted(ids)[:4])) + (", ..." if len(ids) > 4 else "")
    return f"block{'s' if len(ids) > 1 else ''} {shown} of {total if isinstance(total, int) else '?'}"


_AUX: dict[tuple, str] = {}


def auxiliary(path) -> str:
    """What `path` is when it is not a standalone model ('' for a model or an unreadable header). #1674."""
    path = Path(path)
    part = _PART.match(path.name)
    if part:
        return f"a split part ({int(part.group(2))} of {int(part.group(3))})"
    try:
        st = path.stat()
    except OSError:
        return ""
    at = (str(path.resolve()), st.st_size, st.st_mtime_ns)
    if at not in _AUX:
        _AUX[at] = _auxiliary(path)
    return _AUX[at]


def _auxiliary(path: Path) -> str:
    import struct
    try:
        meta, names = _header(path)
    except (OSError, ValueError, struct.error):
        return ""
    parts = meta.get("split.count")
    if isinstance(parts, int) and parts > 1:
        return f"a split part ({int(meta.get('split.no') or 0) + 1} of {parts})"
    kind = str(meta.get("general.type") or "model").lower()
    if kind != "model":
        return f"{'an' if kind[:1] in 'aeiou' else 'a'} {kind} file (general.type {kind})"
    arch = str(meta.get("general.architecture") or "")
    if any(d in arch.lower() for d in DRAFTERS):
        return f"a speculative drafter (architecture {arch})"
    if not names:
        return ""
    if not arch:
        return "a tensor file with no general.architecture"
    blocks = {int(n.split(".")[1]) for n in names if n.startswith("blk.") and n.split(".")[1].isdigit()}
    nextn = {int(n.split(".")[1]) for n in names if n.startswith("blk.") and ".nextn." in n}
    total = meta.get(f"{arch}.block_count")
    if blocks and blocks <= nextn:
        return f"an MTP head ({_blocks(blocks, total)})"
    if "token_embd.weight" not in names:
        return f"a layer shard ({_blocks(blocks, total)}, no token embedding)"
    if isinstance(total, int) and blocks and len(blocks) < total:
        return f"a layer shard ({_blocks(blocks, total)})"
    return ""


def auxiliaries(where=None) -> list[tuple[Path, str]]:
    """Each GGUF in the router's dir that is not a standalone model, with what it is. #1674."""
    where = Path(where) if where else models_dir()
    found = [(p, auxiliary(p)) for p in sorted(where.glob("*.gguf")) if p.is_file()]
    return [(p, why) for p, why in found if why]


def quarantine_dir(day: str = "") -> Path:
    import time
    return models_dir().parent / QUARANTINE.format(day=day or time.strftime("%Y-%m-%d"))


def set_aside(path, where=None) -> Path:
    """Move `path` (a link stays a link) into the quarantine dir under a free name; never deletes. #1674."""
    import shutil
    path, where = Path(path), Path(where) if where else quarantine_dir()
    where.mkdir(parents=True, exist_ok=True)
    dest, n = where / path.name, 1
    while dest.exists() or dest.is_symlink():
        dest, n = where / f"{path.stem}.{n}{path.suffix}", n + 1
    shutil.move(str(path), str(dest))
    return dest


def set_aside_copies(name: str, size: int = 0) -> list[Path]:
    """Files under `name`, or set_aside's renamed `stem.N.gguf`, in any quarantine dir; only `size` bytes when given. #1989."""
    stem, suffix = Path(name).stem, Path(name).suffix
    renamed = re.compile(rf"{re.escape(stem)}\.\d+{re.escape(suffix)}")
    out = []
    for d in sorted(models_dir().parent.glob(QUARANTINE.format(day="*"))):
        if d.is_symlink() or not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            if (f.name == name or renamed.fullmatch(f.name)) and f.is_file() \
                    and (not size or f.stat().st_size == size):
                out.append(f)
    return out


def held_aside(repo: str, name: str, size: int = 0, conn=None) -> Path | None:
    """The copy of `repo`'s `name` this machine fetched and set aside, still in quarantine, else None. #1989."""
    copies = set_aside_copies(name, size)
    if not copies:
        return None
    from harness import downloads
    with downloads.store(conn) as c:
        return copies[0] if downloads.removed_file(c, repo, downloads.GGUF, name) else None


def _servable(f: dict) -> bool:
    name = str(f.get("rfilename", ""))
    return (name.lower().endswith(".gguf") and "/" not in name
            and not name.lower().startswith("mmproj")
            and "imatrix" not in name.lower()
            and not _SPLIT.search(name))

def shard_sets(siblings) -> dict[str, int]:
    """Total bytes of each complete split variant, keyed by its stem. #438."""
    parts: dict[str, dict[int, int]] = {}
    want: dict[str, int] = {}
    for f in siblings or []:
        name = str(f.get("rfilename", ""))
        m = _PART.match(name)
        base = name.rsplit("/", 1)[-1].lower()
        if not m or base.startswith("mmproj") or "imatrix" in base:
            continue
        parts.setdefault(m.group(1), {})[int(m.group(2))] = int(f.get("size") or 0)
        want[m.group(1)] = int(m.group(3))
    return {stem: sum(p.values()) for stem, p in parts.items()
            if len(p) == want[stem] and all(p.values())}

def _singles(siblings) -> list[tuple[str, int]]:
    """Servable single files, less any stray far smaller than a split variant."""
    files = [(str(f["rfilename"]), int(f.get("size") or 0))
             for f in siblings or [] if _servable(f)]
    sets = shard_sets(siblings)
    floor = min(sets.values()) // STRAY if sets else 0
    return [(n, s) for n, s in files if s > 0 and s >= floor]

def smallest(siblings) -> int:
    """Bytes of the cheapest variant, single file or split set, or 0 if none."""
    sizes = [s for _, s in _singles(siblings)] + list(shard_sets(siblings).values())
    return min(sizes, default=0)

def only(siblings) -> bool:
    """GGUF weights and nothing MLX or torch could load instead."""
    names = [str(f.get("rfilename", "")).lower() for f in siblings or []]
    return (any(n.endswith(".gguf") for n in names)
            and not any(n.endswith(".safetensors") for n in names))

def in_card(card) -> bool:
    """Whether a card names GGUF weights, the ones llama-server enforces a reply schema on. #2233."""
    card = card or {}
    return str(card.get("library") or "").lower() in ("gguf", "llama.cpp") or "gguf" in str(card.get("card_tags") or "").lower()


def gguf_first(siblings) -> bool:
    """GGUF-only, or top-level GGUF beside no config.json, so mlx-lm cannot load the repo. #911."""
    top = {str(f.get("rfilename", "")).lower() for f in siblings or []}
    return only(siblings) or ("config.json" not in top and any(map(_servable, siblings or [])))

def choose(siblings, ceiling: int) -> tuple[str, int] | None:
    """The file to fetch: (name, bytes), or None if none fits."""
    fits = [(n, s) for n, s in _singles(siblings) if s <= ceiling]
    for quant in PREFERRED:
        for name, size in fits:
            if quant in name.lower():
                return name, size
    return max(fits, key=lambda f: f[1]) if fits else None


def path_of(repo: str, conn=None) -> Path | None:
    """The recorded GGUF file for `repo` on this machine, if still there. #411."""
    from harness import downloads
    return downloads.path_of(repo, conn, kind=downloads.GGUF)


def fetched(repo: str, conn=None) -> str | None:
    """The stem llama-server's router serves this repo under, if on disk."""
    path = path_of(repo, conn)
    return path.name[:-len(".gguf")] if path else None


def _hub_pick(repo: str, conn=None, skipped=None):
    """(hub row, snapshot dir, file name) adopt() would link for `repo`, or None; auxiliary GGUFs go to `skipped`. A read."""
    from harness import download_state, downloads
    from harness import inspect as ins
    with downloads.store(conn) as c:
        rows = downloads.live(c, repo=repo, kind=downloads.HUB)
    for row in rows:
        snaps = Path(row["path"]) / "snapshots"
        if row["state"] != download_state.COMPLETE or not snaps.is_dir():
            continue
        for snap in sorted(snaps.iterdir()):
            files = []
            for f in snap.iterdir():
                # Split parts stay listed: choose() never takes one, and they size the stray floor. #438.
                single = f.name.lower().endswith(".gguf") and not _PART.match(f.name)
                why = auxiliary(f) if single and f.is_file() else ""
                if why and skipped is not None:
                    skipped.append((f.name, why))
                elif f.is_file() and not why:
                    files.append({"rfilename": f.name, "size": f.stat().st_size})
            pick = choose(files, ins.ceiling_bytes()) if gguf_first(files) else None
            if pick:
                return row, snap, pick[0]
    return None


def hub_stem(repo: str, conn=None) -> str | None:
    """The stem a GGUF-only hub download of `repo` is served under once adopted. #583."""
    got = _hub_pick(repo, conn)
    return got[2][:-len(".gguf")] if got else None


def adopt(conn, repo: str) -> str:
    """Link a whole GGUF-only hub download into the router's dir. #301.

    A write the fetch tier makes for text-lane repos only (#303, RULE #334).
    """
    from harness import downloads
    import sys
    if path_of(repo, conn):
        return ""
    skipped: list = []
    got = _hub_pick(repo, conn, skipped)
    for name, why in skipped:
        print(f"  gguf: {repo}: not linking {name}: {why}, not a model llama-server serves alone",
              file=sys.stderr)
    if not got:
        return ""
    row, snap, name = got
    models_dir().mkdir(parents=True, exist_ok=True)
    link = models_dir() / name
    target = (snap / name).resolve()
    if not link.exists():
        link.symlink_to(target)
    downloads.record(conn, row["repo"], downloads.GGUF, link,
                     file=name, origin=downloads.LINK, source=str(target))
    return name


def adopt_pending(conn, refresh: bool = True) -> list[str]:
    """adopt() each complete text-lane hub download that has no GGUF row."""
    from harness import downloads, lanes
    out, linked = [], []
    for row in downloads.complete_hub(conn):
        got = conn.execute(
            "SELECT lane FROM proposals WHERE id = ? OR lower(name) = ?",
            (row["proposal_id"], row["repo"].lower())).fetchone()
        name = got and lanes.canonical(got["lane"] or "") in lanes.GGUF_SERVED \
            and adopt(conn, row["repo"])
        if name:
            out.append(row["repo"])
            linked.append(Path(name).stem)
    if out:
        refresh_router(expect=tuple(linked)) if refresh else note_unlisted(linked)
    return out


#: GGUF stems a fetch linked without restarting the router, under the soh home. #1084.
UNLISTED = "router-unlisted.json"


def _unlisted_path() -> Path:
    from harness import paths
    return paths.home() / UNLISTED


def listable(stems, where=None) -> list[str]:
    """The stems whose GGUF is in the router's dir and is a model, which a restarted router lists. #2018."""
    where = Path(where) if where else models_dir()
    return [s for s in stems if s and (where / f"{s}.gguf").is_file() and not auxiliary(where / f"{s}.gguf")]


def unlisted() -> list[str]:
    """Stems a day fetch linked that the router does not list yet; a deleted or auxiliary one is pruned. #1084, #2018."""
    import json
    try:
        got = json.loads(_unlisted_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return listable([str(s) for s in got]) if isinstance(got, list) else []


def note_unlisted(stems) -> None:
    """Remember stems the router does not list yet, for the next sweep to restart it once. #1084."""
    import json
    got = sorted(set(unlisted()) | {s for s in stems if s})
    path = _unlisted_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(got), encoding="utf-8")


#: GGUF stems and hub repos deleted under a running router, which lists them until it restarts. #780.
REMOVED = "router-removed.json"


def _removed_path() -> Path:
    from harness import paths
    return paths.home() / REMOVED


def removed() -> list[str]:
    import json
    try:
        got = json.loads(_removed_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(s) for s in got] if isinstance(got, list) else []


def note_removed(names) -> None:
    """Remember what a delete took from under the router, for the next relist to restart it once. #780."""
    import json
    got = sorted(set(removed()) | {s for s in names if s})
    path = _removed_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(got), encoding="utf-8")


def pending() -> list[str]:
    """What the router's listing is stale for: stems it does not list yet and names it still lists. #1084, #780."""
    return unlisted() + removed()


def relist() -> str:
    """Restart the router once for what fetches left unlisted or deletes removed; '' when there was nothing or it answered. #1084, #780."""
    if not pending():
        _unlisted_path().unlink(missing_ok=True)
        return ""
    why = refresh_router(expect=tuple(unlisted()))
    if not why:
        _unlisted_path().unlink(missing_ok=True)
        _removed_path().unlink(missing_ok=True)
    return why or ""


def router_restart_argv(platform: str) -> list[str]:
    """The command that restarts the llama-server router on this platform. #319, #327."""
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    if platform == "darwin":
        return [str(scripts / "launchd.sh"), "restart", "eval"]
    import sys
    return [sys.executable, str(scripts / "with-gpu-lock"), "bash",
            str(scripts / "services.sh"), "restart", "llamacpp"]


def router_ready(expect=(), get=None) -> bool:
    """True when the router answers /health ok and lists every stem in `expect`. #1012."""
    from harness import router
    ask = get or router._get
    try:
        if (ask("/health") or {}).get("status") != "ok":
            return False
    except Exception:  # noqa: BLE001
        return False
    have = router.statuses(get) if expect else {}
    return have is not None and all(s in have for s in expect if s)


def wait_router(expect=(), timeout=None, get=None, clock=None, sleep=None) -> str:
    """"" once router_ready, else why the wait gave up after `timeout` seconds. #1012."""
    import time
    from harness import router
    timeout = READY_TIMEOUT_S if timeout is None else timeout
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    end = clock() + timeout
    while not router_ready(expect, get):
        if clock() >= end:
            listing = f" listing {', '.join(s for s in expect if s)}" if any(expect) else ""
            return (f"the router at {router.url()} did not answer /health ok{listing} "
                    f"within {timeout:g} s of its restart")
        sleep(READY_POLL_S)
    return ""


def refresh_router(expect=(), run=None, wait=None) -> str:
    """Restart the eval server so its router sees a new file, then wait until it answers. #319, #1012."""
    import subprocess
    import sys
    from harness import heartbeat, live_gate, load_log, paths
    # The canary's isolated home screens through the live router and names it in LH_SERVING_HOME. #1006.
    why = live_gate.refusal(paths.home(), "restarting the eval router", os.environ.get(load_log.SERVING_ENV, ""))
    if why:
        print(f"  router restart: {why}", file=sys.stderr)
        return why
    # The restart's own with-gpu-lock lets go when kickstart returns; held to here, no queued eval meets it down. #1181.
    # A loop waiting here reads the holder's deadline and beat; its own hold is bounded by the /health wait. #1238.
    with heartbeat.held("external", READY_TIMEOUT_S, say=lambda m: print(f"  router restart: {m}", flush=True)):
        (run or subprocess.run)(router_restart_argv(sys.platform), check=False)
        why = (wait or wait_router)(tuple(expect))
    if not why:
        _removed_path().unlink(missing_ok=True)
    if why:
        print(f"  router restart: {why}; a screen now would be refused_by_gateway", file=sys.stderr)
    return why


def download(repo: str, filename: str, hf_download=None, refresh=None,
             conn=None, origin: str = "", source: str = "") -> str:
    from harness import download_state, downloads, egress
    if hf_download is None:
        from huggingface_hub import hf_hub_download

        def hf_download(repo, filename, local_dir):
            return hf_hub_download(repo_id=repo, filename=filename,
                                   local_dir=local_dir)
    models_dir().mkdir(parents=True, exist_ok=True)
    with downloads.store(conn) as c, egress.watching(c, repo, source=source):
        rid = downloads.start(c, repo, downloads.GGUF, models_dir() / filename, file=filename,
                              origin=origin or downloads.FETCH, reason=download_state.REFETCH, source=source or None)
        try:
            # hf_hub_download stages the file under local_dir/.cache until it is whole. #771.
            with downloads.landing(models_dir() / ".cache", models_dir() / filename, what=repo):
                where = hf_download(repo, filename, str(models_dir()))
        except BaseException:
            downloads.finish(c, rid, failed=True)
            raise
        downloads.finish(c, rid)
        landed = models_dir() / filename
        why = auxiliary(landed)
        if why:
            moved = set_aside(landed)
            downloads.removed(c, landed, by=f"auxiliary: {why}")
            raise Auxiliary(f"{filename} is {why}, not a model llama-server serves alone; moved to {moved}")
    refresh() if refresh else refresh_router(expect=(Path(filename).stem,))
    return str(where)


def record_existing(path, repo: str = "", refresh=None, conn=None,
                    origin: str = "") -> str:
    """Record a GGUF already on disk, writing the row download() would have. #783.

    A file placed by hand is a real case: curl, a copy, an external drive. Until
    this existed, fetch-gguf.sh was the only way to get a row, and
    harness.context.plan iterates the store, so a hand-placed file got no plan
    and no preset section. It was still advertised, because the router lists
    --models-dir directly, so it served at the [*] defaults and nothing said
    why. Measured on a 12 GB card with a 32B: the unplanned defaults reached 98
    percent of host RAM and generated 2.07 tok/s against 2.52 planned.

    NOT HASHED. The downloads table has no hash column and the fetch path does
    not hash either, so a digest here would have nowhere to go and nothing to
    compare against. Recording exactly the columns the fetch path records is
    what keeps a hand-placed file indistinguishable from a fetched one
    everywhere downstream.
    """
    from harness import downloads
    path = Path(path)
    if path.suffix.lower() != ".gguf":
        raise ValueError(f"not a gguf: {path.name}")
    if not path.is_file():
        raise FileNotFoundError(path)
    why = auxiliary(path)
    if why:
        raise Auxiliary(f"{path.name} is {why}, not a model llama-server serves alone")
    # The router reads ONE directory. A row for a file outside it would price
    # VRAM in the plan for something that can never be loaded.
    where = models_dir().resolve()
    if path.resolve().parent != where:
        raise ValueError(f"{path.name} is outside the models dir {where}")
    with downloads.store(conn) as c:
        if downloads.live(c, path=path):
            raise ValueError(f"already recorded: {path.name}")
        # repo stays empty when provenance is unknown. Inventing one would have
        # the fetch tier believe in a hub repo nobody can re-fetch from.
        downloads.record(c, repo, downloads.GGUF, path, file=path.name,
                         origin=origin or downloads.SCRIPT)
    # The file was already visible to the router; the PLAN is what is new, and
    # the preset is only read at startup.
    refresh() if refresh else refresh_router(expect=(path.stem,))
    return path.name


def _usage() -> str:
    return ("usage: python -m harness.gguf REPO FILE.gguf\n"
            "       python -m harness.gguf record PATH [REPO]")


if __name__ == "__main__":
    import sys
    from harness import downloads as _downloads
    from harness import env
    env.guard()
    argv = sys.argv[1:]
    if argv[:1] == ["record"]:
        if len(argv) not in (2, 3):
            sys.exit(_usage())
        print(record_existing(argv[1], repo=argv[2] if len(argv) == 3 else "",
                              origin=_downloads.SCRIPT))
    elif len(argv) == 2:
        with env.online():
            print(download(argv[0], argv[1], origin=_downloads.SCRIPT))
    else:
        sys.exit(_usage())
