"""Hugging Face weights from a ModelScope mirror, on their own egress budget and checked against the HF listing. #2483."""
from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from harness import atomic_file, paths

#: "0" turns the mirror off.
ENV = "SOH_MIRROR"
API = "https://www.modelscope.cn/api/v1/models/{repo}"
FILES = API + "/repo/files?Revision={rev}&Recursive=true"
RAW = API + "/repo?Revision={rev}&FilePath={path}"
REVISION = "master"
CHUNK = 1 << 20
TIMEOUT_S = 20.0
SUBDIR = "mirror"


class Refused(RuntimeError):
    """The mirror is not used for this fetch: the repo is not there, a file is missing, the budget is spent or a digest differs."""


class Mismatch(Refused):
    """A file's bytes or size differ from what Hugging Face lists: nothing of it is kept."""


class NotFound(RuntimeError):
    """The mirror answers that the repo is not there."""


def live() -> bool:
    """Whether this run is the live deploy: its home is the live store's and the code is the deploy checkout. A dev checkout, test or agent worktree is not."""
    return paths.is_live(paths.home() / "discovery.db") and paths.runs_elsewhere() is None


def enabled(environ=None) -> bool:
    return (os.environ if environ is None else environ).get(ENV, "1") != "0" and live()


def _only_live() -> None:
    if not live():
        raise Refused("this run is not the live deploy, which alone downloads from the mirror")


def _get_json(url: str) -> dict:
    _only_live()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "soh-mirror"}), timeout=TIMEOUT_S) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise NotFound(url) from exc
        raise


def _chunks(repo: str, path: str):
    _only_live()
    url = RAW.format(repo=urllib.parse.quote(repo, safe="/"), rev=REVISION, path=urllib.parse.quote(path, safe=""))
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "soh-mirror"}), timeout=TIMEOUT_S) as r:
        while block := r.read(CHUNK):
            yield block


@dataclass
class Via:
    """How the mirror is asked: `get(url)` answers the file listing's JSON, `chunks(repo, path)` yields a file's bytes."""
    get: object = _get_json
    chunks: object = _chunks


def files(repo: str, via: Via | None = None) -> list[dict] | None:
    """The mirror's files for `repo` as {"path", "size", "sha256"}, None when it is not published there."""
    via = via or Via()
    try:
        got = via.get(FILES.format(repo=urllib.parse.quote(repo, safe="/"), rev=REVISION))
    except NotFound:
        return None
    rows = (got.get("Data") or {}).get("Files") or []
    return [{"path": str(f.get("Path") or f.get("Name") or ""), "size": int(f.get("Size") or 0),
             "sha256": str(f.get("Sha256") or "").lower()} for f in rows if (f.get("Type") or "blob") == "blob"]


def _digest(sibling: dict | None) -> str:
    return str(((sibling or {}).get("lfs") or {}).get("sha256") or "").lower()


def _size(sibling: dict | None) -> int:
    s = sibling or {}
    return int(s.get("size") or (s.get("lfs") or {}).get("size") or 0)


def verify(siblings, found: list[dict], wanted) -> str:
    """Why the mirror's listing cannot stand in for Hugging Face's for `wanted`, "" when it can.

    Every wanted file must be mirrored at the size Hugging Face lists; every weight file must carry a
    Hugging Face digest, and a digest the mirror also states must match it.
    """
    from harness import downloads
    hf = {str(s.get("rfilename", "")): s for s in siblings or []}
    there = {f["path"]: f for f in found or []}
    for name in wanted:
        theirs, ours = there.get(name), hf.get(name)
        if theirs is None:
            return f"{name} is not on the mirror"
        size = _size(ours)
        if size and theirs["size"] and theirs["size"] != size:
            return f"{name}: the mirror holds {theirs['size']} bytes, Hugging Face lists {size}"
        want = _digest(ours)
        if want and theirs["sha256"] and theirs["sha256"] != want:
            return f"{name}: the mirror's sha256 differs from Hugging Face's listing"
        if not want and name.lower().endswith(downloads.WEIGHT_SUFFIXES):
            return f"{name}: Hugging Face lists no digest to check the mirror's weights against"
    return ""


def _stream(via: Via, repo: str, name: str, to: Path, sibling: dict | None) -> str:
    """Write `name` to `to`; its sha256. A size or digest Hugging Face does not list is no reason to refuse, a different one is."""
    to.parent.mkdir(parents=True, exist_ok=True)
    h, n = hashlib.sha256(), 0
    with open(to, "wb") as f:
        for block in via.chunks(repo, name):
            f.write(block)
            h.update(block)
            n += len(block)
    size, want, got = _size(sibling), _digest(sibling), h.hexdigest()
    if size and n != size:
        raise Mismatch(f"{name}: {n} bytes came from the mirror, Hugging Face lists {size}")
    if want and got != want:
        raise Mismatch(f"{name}: the downloaded sha256 differs from Hugging Face's listing")
    return got


def _commit(names, sums) -> str:
    return hashlib.sha1("\n".join(f"{n} {sums[n]}" for n in sorted(names)).encode()).hexdigest()


def land_hub(repo: str, names, siblings, root: Path, via: Via | None = None) -> str:
    """`names` into the Hugging Face cache layout at `root` (models--org--name), each file checked; the snapshot dir.

    A failure removes what this call wrote, and nothing already in `root`.
    """
    via = via or Via()
    hf = {str(s.get("rfilename", "")): s for s in siblings or []}
    blobs, made, sums = root / "blobs", [], {}
    try:
        for name in names:
            tmp = blobs / f"{SUBDIR}-{hashlib.sha1(name.encode()).hexdigest()[:16]}.incomplete"
            made.append(tmp)
            sums[name] = _stream(via, repo, name, tmp, hf.get(name))
            blob = blobs / (_digest(hf.get(name)) or sums[name])
            atomic_file.replace(tmp, blob)
            made.append(blob)
        commit = _commit(names, sums)
        snap = root / "snapshots" / commit
        for name in names:
            link = snap / name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.unlink(missing_ok=True)
            link.symlink_to(os.path.relpath(blobs / (_digest(hf.get(name)) or sums[name]), link.parent))
            made.append(link)
        (root / "refs").mkdir(parents=True, exist_ok=True)
        (root / "refs" / "main").write_text(commit, encoding="utf-8")
    except BaseException:
        for p in reversed(made):
            p.unlink(missing_ok=True)
        raise
    return str(snap)


def land_file(repo: str, name: str, siblings, local_dir: Path, via: Via | None = None) -> str:
    """One file into `local_dir`, as hf_hub_download's local_dir does, checked first; its path."""
    via = via or Via()
    hf = next((s for s in siblings or [] if s.get("rfilename") == name), None)
    tmp = Path(local_dir) / ".cache" / SUBDIR / f"{name}.incomplete"
    try:
        _stream(via, repo, name, tmp, hf)
        to = Path(local_dir) / name
        to.parent.mkdir(parents=True, exist_ok=True)
        atomic_file.replace(tmp, to)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return str(to)


def check(repo: str, wanted, siblings, conn, via: Via | None = None, now: float | None = None) -> None:
    """Return when the mirror holds every wanted file at Hugging Face's size and digests and its own budget has room; Refused otherwise."""
    from harness import egress
    via = via or Via()
    try:
        found = files(repo, via)
    except Exception as exc:  # noqa: BLE001
        raise Refused(f"the mirror did not answer: {str(exc)[:120]}") from exc
    if found is None:
        raise Refused("not published on the mirror")
    why = verify(siblings, found, wanted)
    if why:
        raise Refused(why)
    hold = egress.refusal(conn, sum(_size(next((s for s in siblings or [] if s.get("rfilename") == n), None)) for n in wanted),
                          now, source=egress.MIRROR)
    if hold:
        raise Refused(hold.why)
