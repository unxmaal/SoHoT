"""Weights on disk: what was fetched or found, where, and when it went. #411.

The fetch tier writes a row when it downloads, `lh disk` and discovery's
cleanup stamp `removed_at` when they delete, and every reader asks this table
rather than decoding the HF hub tree. The hub tree stays the ground truth for
what is physically present; `drift` names where the two disagree.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from harness import download_state as ds
from harness import machine_scope
from harness.nimble_models import KIND as MERGED

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

HUB, GGUF = "hub", "gguf"
KINDS = (HUB, GGUF, MERGED)
#: How a row arrived.
FETCH, LINK, SCRIPT, SCAN, BACKFILL, PARTIAL = (
    "fetch", "hub-link", "script", "scan", "backfill", "partial")

#: A snapshot with only a card is not a download: Marlin-2B had LICENSE and
#: README and was screened as if present. #399.
#: adapter_config.json: a peft adapter is loadable onto the base it names. #423.
LOADABLE = ("config.json", "model_index.json", "adapter_config.json")
WEIGHT_SUFFIXES = (".safetensors", ".bin", ".gguf", ".npz", ".pt", ".pth",
                   ".ckpt", ".onnx", ".nemo")

#: Config keys whose value names a repo you must ALSO have on disk. #196.
REQUIRES_KEYS = ("text_tokenizer", "tokenizer_name", "audio_tokenizer",
                 "codec_model", "vocoder", "base_model",
                 # A peft adapter's base, from adapter_config.json. #423.
                 "base_model_name_or_path")
#: Repo-shaped and NOT a requirement: where the config came from.
PROVENANCE_KEYS = {
    "_name_or_path": "where the config came from, not what it needs",
}
_REPO = re.compile(r"^[A-Za-z0-9][\w.-]*/[\w.-]+$")
#: Row id -> the open lock file this process holds while it writes; a handle, never read as state. #704, #1734.
_HELD: dict[int, object] = {}
#: Seconds between looks at the bytes a download has written; each growth beats the loop's heartbeat. #771.
PROGRESS_POLL_S = 60.0


def _allocated(st) -> int:
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


def landed_bytes(*roots) -> int:
    """Bytes allocated under these files and trees, symlinks not followed: data written, not a preallocated size. #771."""
    total = 0
    for root in roots:
        try:
            st = os.lstat(root)
        except OSError:
            continue
        if not os.path.isdir(root):
            total += _allocated(st) if os.path.isfile(root) and not os.path.islink(root) else 0
            continue
        for d, _dirs, files in os.walk(root):
            for name in files:
                try:
                    st = os.lstat(os.path.join(d, name))
                except OSError:
                    continue
                if not os.path.islink(os.path.join(d, name)):
                    total += _allocated(st)
    return total


class Landing:
    """Beats the loop's heartbeat each time the bytes under `roots` grew past what they held at the start. #771."""

    def __init__(self, roots, what: str = ""):
        self.roots, self.what = tuple(roots), what
        self.base = self.last = landed_bytes(*self.roots)
        self._stop = None
        self._thread = None

    def tick(self) -> bool:
        from harness import heartbeat
        now = landed_bytes(*self.roots)
        if now <= self.last:
            return False
        self.last = now
        heartbeat.landed(now - self.base, self.what)
        return True

    def _run(self) -> None:
        while not self._stop.wait(PROGRESS_POLL_S):
            self.tick()

    def __enter__(self) -> "Landing":
        import threading

        from harness import heartbeat
        if heartbeat._mine() is not None:
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._run, name="download-landing", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        if self._thread is not None:
            self._stop.set()
            self._thread.join()
            self.tick()


def landing(*roots, what: str = "") -> Landing:
    return Landing(roots, what)


def lock_path(path_key: str) -> Path:
    from harness import paths
    return paths.home() / "locks" / f"download-{hashlib.sha1(path_key.encode()).hexdigest()[:16]}.lock"


def _try_lock(f) -> bool:
    try:
        if fcntl is not None:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False


def _unlock(f) -> bool:
    try:
        if fcntl is not None:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        else:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        return False
    return True


def _drop_lock(path_key: str) -> bool:
    """Remove a finished download's lock file; False when it could not be removed."""
    try:
        lock_path(path_key).unlink(missing_ok=True)
    except OSError:
        return False
    return True


class Busy(RuntimeError):
    """A download a live process is writing: a second start or a removal of it loses. #1734."""


def _take(path_key: str):
    """This download's lock, open and held until release; Busy when a live process holds it. #704, #1734."""
    p = lock_path(path_key)
    p.parent.mkdir(parents=True, exist_ok=True)
    f = p.open("a+b")
    if _try_lock(f):
        return f
    f.close()
    raise Busy(f"{path_key} is being downloaded by a live process")


def _let_go(f) -> None:
    _unlock(f)
    f.close()


def release(rid: int) -> None:
    f = _HELD.pop(rid, None)
    if f is not None:
        _let_go(f)


def held_elsewhere(path_key: str) -> bool | None:
    """Whether a live process holds this download's lock; None when no lock file says either way."""
    p = lock_path(path_key)
    try:
        if not p.exists():
            return None
        f = p.open("a+b")
    except OSError:
        return None
    try:
        if _try_lock(f):
            _unlock(f)
            return False
        return True
    finally:
        f.close()


@contextmanager
def store(conn=None):
    from harness import runs
    with runs.store(conn) as c:
        yield c


def hf_home() -> Path:
    from harness import env
    return env.weights_home()


def hub_root() -> Path:
    return hf_home() / "hub"


def gguf_root() -> Path:
    from harness import gguf
    return gguf.models_dir()


def hub_dir(repo: str) -> Path:
    """Where huggingface_hub puts `repo`, in its own spelling."""
    try:
        from huggingface_hub.file_download import repo_folder_name
        name = repo_folder_name(repo_id=repo, repo_type="model")
    except ImportError:
        name = "models--" + "--".join(repo.split("/"))
    return hub_root() / name


def _repo_from_dir(name: str) -> str:
    """Only for a hub dir no row explains, at backfill or `lh disk --record`."""
    return name[len("models--"):].replace("--", "/", 1)


def key(path) -> str:
    """A path as rows store it: parent resolved, the entry itself not followed."""
    p = Path(path).expanduser()
    return str(Path(os.path.realpath(p.parent)) / p.name)


def loadable(kind: str, path) -> bool:
    """The #399 check: config or weights present, not just a card."""
    p = Path(path)
    if kind == GGUF:
        return p.name.lower().endswith(".gguf") and p.exists()
    snaps = p / "snapshots"
    if not snaps.is_dir():
        return False
    for f in snaps.rglob("*"):
        if (f.name in LOADABLE or f.name.endswith(WEIGHT_SUFFIXES)) and f.exists():
            return True
    return False


def offline_gap(kind: str, path, revision: str = "main") -> str:
    """Why huggingface_hub offline cannot open this hub dir at `revision`, or "". #799."""
    p = Path(path)
    if kind == GGUF:
        return "" if loadable(kind, p) else f"{p.name} is not on disk"
    try:
        commit = (p / "refs" / revision).read_text(encoding="utf-8").strip()
    except OSError:
        return (f"{p.name} has no refs/{revision}, so an offline load finds no "
                f"snapshot for it")
    snap = p / "snapshots" / commit
    if not snap.is_dir():
        return f"{p.name} refs/{revision} names snapshot {commit}, which is not on disk"
    found = list(snap.rglob("*"))
    if not any((f.name in LOADABLE or f.name.endswith(WEIGHT_SUFFIXES)) and f.exists() for f in found):
        return f"{p.name} snapshot {commit} holds no config or weights"
    # A snapshot file links to its blob; a link whose blob is gone is a partial copy, not a download. #1776.
    lost = sorted(f.name for f in found if f.is_symlink() and not f.exists())
    if lost:
        return f"{p.name} snapshot {commit} links {', '.join(lost[:3])} to a blob that is not on disk"
    return ""


def _measure(kind: str, path) -> tuple[int, int]:
    p = Path(path)
    if kind == GGUF:
        if p.is_symlink() or not p.is_file():
            return 0, int(p.exists())
        return p.stat().st_size, 1
    size = files = 0
    for top, _, names in os.walk(p / "blobs", followlinks=False):
        for f in names:
            full = os.path.join(top, f)
            if not os.path.islink(full):
                size += os.lstat(full).st_size
    for top, _, names in os.walk(p / "snapshots", followlinks=False):
        files += len(names)
    return size, files


def config_of(path) -> dict:
    out: dict = {}
    for name in ("adapter_config.json", "config.json"):
        for cfg in sorted(Path(path).glob(f"snapshots/*/{name}")):
            try:
                got = json.loads(cfg.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                got = {}
            out.update(got if isinstance(got, dict) else {})
            break
    return out


def requires_in(config: dict, repo: str) -> list[str]:
    out = []
    for k in REQUIRES_KEYS:
        value = config.get(k)
        if isinstance(value, str) and _REPO.match(value) and value != repo:
            out.append(value)
    return sorted(set(out))


def this_machine(conn) -> int:
    from harness import memory_store as ms
    return ms.remember_machine(conn)


def _proposal(conn, name: str):
    if not name:
        return None
    row = conn.execute("SELECT id FROM proposals WHERE name = ?",
                       (name,)).fetchone()
    if row is None:
        row = conn.execute("SELECT id FROM proposals WHERE lower(name) = ?",
                           (name.lower(),)).fetchone()
    return row["id"] if row else None


def live(conn, *, repo: str = "", kind: str = "", path: str = "") -> list[dict]:
    """This machine's rows not yet removed, newest first."""
    here, args = machine_scope.here(conn, "downloads.mine")
    sql = f"SELECT * FROM downloads WHERE state <> '{ds.REMOVED}' AND {here}"
    if repo:
        sql += " AND lower(repo) = ?"
        args += (repo.lower(),)
    if kind:
        sql += " AND kind = ?"
        args += (kind,)
    if path:
        sql += " AND path = ?"
        args += (key(path),)
    return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC", args)]


def start(conn, repo: str, kind: str, path, *, file: str = "", origin: str = FETCH, proposal: str = "",
          reason: str = "", source: str | None = None, at: float | None = None) -> int:
    """A download about to begin under its lock, fetching until finish(); a finished row on the path reopens only for a named reason. #1734."""
    k = key(path)
    f = _take(k)
    try:
        now = time.time() if at is None else at
        got = live(conn, kind=kind, path=path)
        if not got:
            rid = ds.born(conn, ds.FETCHING, ds.STARTED, proposal_id=_proposal(conn, proposal or repo), repo=repo,
                          kind=kind, path=k, file=file, origin=origin, source=source or "", started_at=now,
                          machine_id=this_machine(conn))
        else:
            row, rid = got[0], got[0]["id"]
            cols = {"started_at": now, "finished_at": None}
            if source is not None:
                cols["source"] = source
            if repo and not row["repo"]:
                cols["repo"] = repo
            # Holding the lock proves the last writer of a fetching row let go without finishing.
            why = ds.ABANDONED if row["state"] == ds.FETCHING else reason
            if not ds.move(conn, rid, row["state"], ds.FETCHING, why, **cols):
                conn.commit()
                raise Busy(f"download {rid} moved while {k} was being started")
        conn.commit()
    except BaseException:
        _let_go(f)
        raise
    _HELD[rid] = f
    return rid


def finish(conn, rid: int, path=None, *, failed: bool = False, at: float | None = None) -> dict:
    """Measure what landed and move the row out of fetching; `moved` is False when another writer moved it first."""
    row = dict(conn.execute("SELECT * FROM downloads WHERE id = ?",
                            (rid,)).fetchone())
    where = key(path) if path is not None else row["path"]
    try:
        size, files = _measure(row["kind"], where)
        # Offline loads resolve refs/main; a dir without it is not had. #799.
        complete = 0 if failed else int(loadable(row["kind"], where)
                                        and not offline_gap(row["kind"], where))
        needs = (requires_in(config_of(where), row["repo"])
                 if row["kind"] == HUB and complete else [])
        to = ds.COMPLETE if complete else ds.INCOMPLETE
        got = {"path": where, "bytes": size, "files": files, "requires": json.dumps(needs),
               "finished_at": time.time() if at is None else at}
        moved = ds.move(conn, rid, ds.FETCHING, to, ds.FAILED if failed else ds.FINISHED, **got)
        conn.commit()
    finally:
        release(rid)
        _drop_lock(row["path"])
    if not moved:
        return {**dict(conn.execute("SELECT * FROM downloads WHERE id = ?", (rid,)).fetchone()), "moved": False}
    return {**row, **got, "complete": complete, "state": to, "moved": True}


def record(conn, repo: str, kind: str, path, *, file: str = "",
           origin: str = FETCH, source: str = "", proposal: str = "",
           at: float | None = None) -> dict:
    """A download that already happened, measured now."""
    rid = start(conn, repo, kind, path, file=file, origin=origin, proposal=proposal,
                reason=ds.RECORDED, source=source, at=at)
    return finish(conn, rid, at=at)


def removed(conn, path, *, by: str, verdict_id=None, repo: str = "",
            kind: str = "", bytes_: int = 0, at: float | None = None,
            origin: str = "") -> int:
    """Move the live rows for `path` to removed, or insert a removed one if nothing recorded it; Busy while a live process writes it."""
    at = time.time() if at is None else at
    got = live(conn, path=path)
    busy = [r["id"] for r in got if in_flight(r)]
    if busy:
        raise Busy(f"download {busy[0]} of {key(path)} is being written by a live process")
    if got:
        for r in got:
            ds.move(conn, r["id"], r["state"], ds.REMOVED, ds.DELETED,
                    removed_at=at, removed_by=by, removal_verdict_id=verdict_id)
        conn.commit()
        return got[0]["id"]
    kind = kind or (GGUF if str(path).lower().endswith(".gguf") else HUB)
    rid = ds.born(conn, ds.REMOVED, ds.HISTORY, proposal_id=_proposal(conn, repo), repo=repo, kind=kind,
                  path=key(path), file=Path(path).name, origin=origin or SCAN, bytes=int(bytes_),
                  machine_id=this_machine(conn), removed_at=at, removed_by=by, removal_verdict_id=verdict_id)
    conn.commit()
    return rid


def removed_file(conn, repo: str, kind: str, file: str) -> bool:
    """Whether this machine recorded `file` from `repo` and then removed it. #1989."""
    from harness import machine_scope
    here, args = machine_scope.here(conn, "downloads.mine")
    return conn.execute(f"SELECT 1 FROM downloads WHERE state = '{ds.REMOVED}' AND {here} "
                        "AND kind = ? AND lower(repo) = ? AND file = ?",
                        args + (kind, repo.lower(), file)).fetchone() is not None


def _complete(conn, repo: str, kind: str = "", stat: bool = True) -> list[dict]:
    rows = [r for r in live(conn, repo=repo, kind=kind) if r["state"] == ds.COMPLETE]
    return [r for r in rows if not stat or Path(r["path"]).exists()]


def have(repo: str, conn=None, *, stat: bool = True) -> bool:
    """A complete download of `repo` on this machine, still present."""
    with store(conn) as c:
        return bool(_complete(c, repo, stat=stat))


def stand_down(conn, repo: str, reason: str) -> int:
    """This machine's complete rows for `repo` moved to stood_down for `reason`, so the fetch tier takes it again. #799, #1734."""
    rows = conn.execute("SELECT id FROM downloads WHERE repo = ? AND state = ? AND machine_id = ?",
                        (repo, ds.COMPLETE, this_machine(conn))).fetchall()
    got = sum(ds.move(conn, r["id"], ds.COMPLETE, ds.STOOD_DOWN, reason) for r in rows)
    conn.commit()
    return got


def path_of(repo: str, conn=None, kind: str = "") -> Path | None:
    """Where `repo`'s weights are: its GGUF file first, else its hub dir."""
    with store(conn) as c:
        rows = _complete(c, repo, kind)
    rows.sort(key=lambda r: (r["kind"] != GGUF, -r["id"]))
    return Path(rows[0]["path"]) if rows else None


def requires(repo: str, conn=None) -> list[str]:
    """Other repos this download's own config named, as recorded."""
    with store(conn) as c:
        rows = _complete(c, repo, HUB, stat=False)
    out = set()
    for r in rows:
        try:
            out.update(json.loads(r["requires"] or "[]"))
        except ValueError:
            continue
    return sorted(out)


def recorded_requires(repo: str, conn=None) -> list[str]:
    """What any whole download of `repo` on this machine named, its weights since removed or not: what a fetch can foresee it needs. #2161."""
    with store(conn) as c:
        here, mine = machine_scope.here(c, "downloads.mine")
        rows = c.execute(f"SELECT requires FROM downloads WHERE lower(repo) = ? AND kind = ? AND state IN (?, ?) AND {here}",
                         (repo.lower(), HUB, ds.COMPLETE, ds.REMOVED, *mine)).fetchall()
    out = set()
    for r in rows:
        try:
            out.update(json.loads(r["requires"] or "[]"))
        except ValueError:
            continue
    return sorted(out)


def complete_hub(conn) -> list[dict]:
    """Every complete hub download on this machine, still present."""
    with store(conn) as c:
        rows = [r for r in live(c, kind=HUB) if r["state"] == ds.COMPLETE]
    return [r for r in rows if Path(r["path"]).exists()]


def in_flight(row: dict) -> bool:
    """A fetching row whose lock a live process holds; one whose writer let go is abandoned, never in flight. #704, #1734."""
    return row.get("state") == ds.FETCHING and held_elsewhere(row["path"]) is True


def liveness(row: dict) -> str:
    """The row's state, with a fetching row nobody holds named abandoned: a view, never stored. #1734."""
    if row.get("state") == ds.FETCHING and not in_flight(row):
        return ds.ABANDONED
    return row.get("state") or ""


def scan(hub: Path, ggufs: Path) -> list[tuple[str, Path]]:
    """What is physically there: (kind, path), symlinked repo dirs skipped."""
    out = []
    if hub.is_dir():
        for d in sorted(hub.iterdir()):
            if d.name.startswith("models--") and d.is_dir() \
                    and not d.is_symlink():
                out.append((HUB, d))
    if ggufs.is_dir():
        for f in sorted(ggufs.iterdir()):
            if f.name.lower().endswith(".gguf"):
                out.append((GGUF, f))
    return out


def drift(conn, hub: Path | None = None, ggufs: Path | None = None) -> dict:
    """Rows whose path is gone, and paths on disk no row explains."""
    hub = Path(hub) if hub is not None else hub_root()
    ggufs = Path(ggufs) if ggufs is not None else gguf_root()
    rows = live(conn)
    # A GGUF lands at its path only once whole, so a download in flight is not drift. #1734.
    gone = [r for r in rows
            if r["origin"] != PARTIAL and not os.path.lexists(r["path"]) and not in_flight(r)]
    known = {r["path"] for r in rows}
    unrecorded = [str(p) for _, p in scan(hub, ggufs) if key(p) not in known]
    return {"gone": gone, "unrecorded": unrecorded}


def _gguf_repo(conn, f: Path, sources: dict) -> tuple[str, str]:
    """(repo, link target) for a GGUF file: its hub row, else the gateway's map."""
    if f.is_symlink():
        target = os.path.realpath(f)
        for r in live(conn, kind=HUB):
            if target.startswith(os.path.realpath(r["path"]) + os.sep):
                return r["repo"], target
        return sources.get(f.name, ""), target
    return sources.get(f.name, ""), ""


def record_unrecorded(conn, hub: Path | None = None,
                      ggufs: Path | None = None, sources: dict | None = None,
                      origin: str = SCAN) -> dict:
    """`lh disk --record`: a row for each present path, gone rows stamped."""
    hub = Path(hub) if hub is not None else hub_root()
    ggufs = Path(ggufs) if ggufs is not None else gguf_root()
    if sources is None:
        sources = gateway_sources()
    got = drift(conn, hub, ggufs)
    for r in got["gone"]:
        removed(conn, r["path"], by="absent at " + origin)
    for kind, p in [x for x in scan(hub, ggufs) if x[0] == HUB] + \
            [x for x in scan(hub, ggufs) if x[0] == GGUF]:
        if str(p) not in got["unrecorded"]:
            continue
        if kind == HUB:
            record(conn, _repo_from_dir(p.name), HUB, p, origin=origin)
        else:
            repo, target = _gguf_repo(conn, p, sources)
            record(conn, repo, GGUF, p, file=p.name,
                   origin=LINK if target else origin, source=target)
    return {"recorded": len(got["unrecorded"]), "gone": len(got["gone"])}


def gateway_sources() -> dict:
    """source_file -> source_repo from the gateway configs."""
    from harness import disk
    out: dict = {}
    try:
        disk._aliases(disk._gateway_files(), out)
    except Exception:  # noqa: BLE001
        return {}
    return out


def snapshot_dir(path: Path) -> Path:
    return path.parent.parent if path.parent.name == "snapshots" else path


def backfill(conn, hub: Path | None = None, ggufs: Path | None = None,
             manifest: Path | None = None) -> dict:
    """Fill `downloads` once from what the store and disk already hold. Reads
    the weights dirs; never writes them."""
    from harness import paths
    hub = Path(hub) if hub is not None else hub_root()
    ggufs = Path(ggufs) if ggufs is not None else gguf_root()
    manifest = (Path(manifest) if manifest is not None
                else paths.home() / "gguf-sources.json")
    now = time.time()
    counts = {"fetch_verdicts": 0, "manifest": 0, "removals": 0, "scanned": 0}

    removals: dict = {}
    if _has_table(conn, "disk_removals"):
        for r in conn.execute("SELECT * FROM disk_removals ORDER BY id"):
            removals.setdefault(key(r["path"]), []).append(dict(r))
    stamped, done = set(), set()

    def settle(rid, row_path, state):
        if os.path.lexists(row_path):
            return
        gone = removals.get(key(row_path))
        if gone:
            last = max(gone, key=lambda r: r["removed_at"])
            stamped.add(last["id"])
            by, at, vid = last["source"] or "lh disk", last["removed_at"], \
                last["verdict_id"]
        else:
            by, at, vid = "absent at backfill", now, None
        ds.move(conn, rid, state, ds.REMOVED, ds.DELETED, removed_at=at, removed_by=by, removal_verdict_id=vid)

    def once(repo, kind, where, **kw):
        if key(where) in done:
            return
        done.add(key(where))
        # A retried migration finds this machine's row for the path, live or removed; another machine's copy is its own. #496, #1931.
        here, args = machine_scope.here(conn, "downloads.mine")
        had = conn.execute(f"SELECT id, path, state FROM downloads WHERE path = ? AND {here} ORDER BY id DESC",
                           (key(where), *args)).fetchone()
        if had:
            # A run killed after record() and before settle() left it live: the rerun settles it. #1887.
            if had["state"] in (ds.COMPLETE, ds.INCOMPLETE):
                settle(had["id"], had["path"], had["state"])
            return
        got = record(conn, repo, kind, where, **kw)
        settle(got["id"], got["path"], got["state"])
        return got

    for v in conn.execute(
            "SELECT v.id, v.run_path, v.decided_at, p.name FROM verdicts v "
            "JOIN proposals p ON p.id = v.proposal_id "
            "WHERE v.tier = 'fetch' AND v.run_path != '' ORDER BY v.id DESC"
            ).fetchall():
        p = Path(v["run_path"])
        kind = GGUF if p.name.lower().endswith(".gguf") else HUB
        once(v["name"], kind, p if kind == GGUF else snapshot_dir(p),
             file=p.name if kind == GGUF else "", origin=BACKFILL,
             at=float(v["decided_at"]))
        counts["fetch_verdicts"] += 1
    conn.execute("UPDATE verdicts SET run_path = '' "
                 "WHERE tier = 'fetch' AND run_path != '' AND run_id IS NULL")

    try:
        listed = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        listed = {}
    for repo, filename in sorted((listed or {}).items()):
        f = ggufs / str(filename)
        target = os.path.realpath(f) if f.is_symlink() else ""
        once(repo, GGUF, f, file=str(filename),
             origin=LINK if target else BACKFILL, source=target)
        counts["manifest"] += 1

    # A removal no row took is history: its own removed row, never a live one.
    for r in [r for rs in removals.values() for r in rs]:
        counts["removals"] += 1
        if r["id"] in stamped:
            continue
        partial = r["grp"] == "incomplete"
        repo = r["repo"] or ""
        if partial:
            here, args = machine_scope.here(conn, "downloads.mine")
            owner = conn.execute(
                f"SELECT repo FROM downloads WHERE path = ? AND {here} ORDER BY id DESC",
                (key(Path(r["path"]).parent.parent), *args)).fetchone()
            repo = owner["repo"] if owner else ""
        ds.born(conn, ds.REMOVED, ds.HISTORY, proposal_id=_proposal(conn, repo), repo=repo,
                kind=GGUF if r["path"].lower().endswith(".gguf") else HUB,
                path=key(r["path"]), file=Path(r["path"]).name, origin=PARTIAL if partial else BACKFILL,
                bytes=int(r["bytes"] or 0), machine_id=this_machine(conn), removed_at=r["removed_at"],
                removed_by=r["source"] or "lh disk", removal_verdict_id=r["verdict_id"])
    if _has_table(conn, "disk_removals"):
        conn.execute("DROP TABLE disk_removals")

    counts["scanned"] = record_unrecorded(conn, hub, ggufs,
                                          origin=BACKFILL)["recorded"]
    conn.commit()
    return counts


def _has_table(conn, table: str) -> bool:
    from harness import memory_store as ms
    return bool(ms._columns(conn, table))
