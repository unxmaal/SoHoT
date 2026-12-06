"""Releases pinned serving stems no hour needs, reloads one at once when a real client asks, and times the reload (#2322)."""
from __future__ import annotations

import json
import sys
import threading
import time

from harness import demand, interactive, paths, pressure, router, screen_window

POLL_S = 5.0
HOUR_NAME = "interactive-hour.json"
RELEASED_NAME = "interactive-released.json"


def _state(name: str):
    return interactive.plan_path().with_name(name)


def _read(name: str) -> dict | None:
    """The record `name` holds, {} when none was written, None when it cannot be read."""
    path = _state(name)
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        print(f"serving_hold: {name} could not be read ({exc})", file=sys.stderr)
        return None
    return got if isinstance(got, dict) else None


def _write(name: str, record: dict) -> None:
    path = _state(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")


def hour_end(now: float) -> float:
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour + 1, 0, 0, 0, 0, -1))


def hour_held(now: float | None = None) -> set[str]:
    """The pinned stems reloaded for a work request that stay held to the end of that local hour; every pinned stem when the record cannot be read."""
    now = time.time() if now is None else now
    got = _read(HOUR_NAME)
    if got is None:
        return {e["stem"] for e in (interactive.read().get("lanes") or {}).values() if e.get("stem")}
    return {str(s) for s in got.get("stems") or []} if float(got.get("until") or 0) > now else set()


def hold_hour(stems, now: float | None = None) -> None:
    now = time.time() if now is None else now
    held = hour_held(now) | set(stems)
    _write(HOUR_NAME, {"until": hour_end(now), "stems": sorted(held)})


def released_at() -> dict[str, float]:
    """The stems this module unloaded outside a window and when; empty when none or unreadable (a reload then waits for the router's own)."""
    return {str(k): float(v) for k, v in (_read(RELEASED_NAME) or {}).items()}


def _mark(released: dict[str, float]) -> None:
    _write(RELEASED_NAME, released)


def reloads_path():
    return paths.home() / "serving" / "reloads.jsonl"


def reloads(since: float = 0.0, path=None) -> list[dict]:
    """The reloads recorded since `since`, oldest first; a line that does not parse is skipped."""
    path = path or reloads_path()
    if not path.exists():
        return []
    out = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if isinstance(row, dict) and float(row.get("at") or 0) >= since:
            out.append(row)
    return out


def lines(rows: list[dict]) -> list[str]:
    """One summary line and one per reload for a printout: seconds from the client's request to the lane loaded."""
    if not rows:
        return ["no released lane has been reloaded for a work request"]
    done = sorted(r["latency_s"] for r in rows if r.get("ok"))
    head = f"{len(rows)} reload(s) for a work request, {len(done)} loaded"
    if done:
        head += f", median {done[len(done) // 2]:.1f} s, worst {done[-1]:.1f} s"
    return [head] + [f"  {time.strftime('%m-%d %H:%M', time.localtime(r['at']))} {r['lane']} ({r['where']}): "
                     f"{'loaded' if r.get('ok') else 'NOT loaded'} in {r['latency_s']:.1f} s from the request, "
                     f"{r['load_s']:.1f} s to load" for r in rows[-5:]]


def reload(plan: dict, requested: dict[str, float], where: str, *, get=None, post=None, sleep=time.sleep,
           clock=time.monotonic, wall=None, say=print) -> list[str]:
    """Load back the stems in `requested` (stem -> when a work request for it started), hold the loaded ones to the end of the hour and record each reload's latency; the stems not loaded. #2322."""
    lanes = {lane: e for lane, e in (plan.get("lanes") or {}).items() if e.get("stem") in requested}
    errors: dict = {}
    t0 = clock()
    missing = screen_window.restore({**plan, "lanes": lanes}, get, post, sleep, clock, errors=errors)
    took, done = clock() - t0, (wall or time.time)()
    loaded = [s for s in requested if s not in missing]
    if loaded:
        hold_hour(loaded, done)
    rows = [{"at": done, "lane": ",".join(sorted(k for k, e in lanes.items() if e["stem"] == s)), "stem": s, "where": where,
             "ok": s not in missing, "latency_s": max(done - at, 0.0), "load_s": took, "why": errors.get(s, "")}
            for s, at in requested.items()]
    path = reloads_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    for r in rows:
        say(f"   serving: {r['lane']} {'reloaded' if r['ok'] else 'NOT reloaded'} for a work request {r['latency_s']:.1f} s after it "
            f"started ({r['where']}); held to the end of the hour")
    return missing


class Watcher:
    """In a screen window, loads a released stem again as soon as a work request for its lane is in the store, and keeps it for the hour. #2322."""

    def __init__(self, plan: dict, gone, kept, *, start_at: float | None = None, get=None, post=None, sleep=time.sleep,
                 clock=time.monotonic, wall=None, say=print) -> None:
        self.plan, self.kept, self.pending = plan, set(kept), set(gone)
        self.reloaded: list[str] = []
        self.start_at = (wall or time.time)() if start_at is None else start_at
        self.kw = {"get": get, "post": post, "sleep": sleep, "clock": clock, "wall": wall, "say": say}
        self._stop, self._thread = threading.Event(), None

    def poll_once(self) -> list[str]:
        """The stems loaded again by a work request since the window opened."""
        from harness import memory_store as ms
        if not self.pending:
            return []
        conn = ms.connect()
        try:
            asked = demand.asked_since(conn, self.plan, self.start_at)
        finally:
            conn.close()
        want: dict[str, float] = {}
        for stem, at in asked:
            if stem in self.pending:
                want.setdefault(stem, at)
        if not want:
            return []
        missing = reload(self.plan, want, "window", **self.kw)
        got = [s for s in want if s not in missing]
        self.pending -= set(got)
        self.reloaded += got
        self.kept |= set(got)
        interactive.keep_in_window(sorted(self.kept))
        return got

    def _run(self) -> None:
        while not self._stop.wait(POLL_S):
            try:
                self.poll_once()
            except Exception as exc:  # noqa: BLE001 - a failed look leaves the window to its own restore, and says so
                print(f"serving_hold: the window's reload check failed ({exc}); the pinned set is restored at its end", file=sys.stderr)

    def start(self) -> "Watcher":
        self._thread = threading.Thread(target=self._run, name="serving-hold", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(interactive.WARM_WAIT_S + 30)


def _tick(conn, now: float, act: bool, get, post, sampler, sleep, clock, wall) -> list[str]:
    plan = interactive.read()
    if not plan.get("lanes") or not interactive.reserved_bytes() or interactive.windowed(now):
        return []
    base, got = screen_window.status(plan, get)
    if got is None:
        return []
    out, rel = [], released_at()
    for stem in [s for s in rel if got.get(s) in router.RESIDENT]:
        rel.pop(stem)
    want: dict[str, float] = {}
    for stem, at in demand.asked_since(conn, plan, min(rel.values())) if rel else []:
        if stem in rel and at >= rel[stem]:
            want.setdefault(stem, at)
    if want:
        out.append(f"serving hold: {', '.join(sorted(want))} asked for by a work request while released")
        if act:
            missing = reload(plan, want, "idle", get=get, post=post, sleep=sleep, clock=clock, wall=wall, say=lambda m: out.append(m))
            for stem in want:
                if stem not in missing:
                    rel.pop(stem, None)
    split = demand.hold_split(conn, plan, now)
    if split is None:
        out.append("serving hold: the request history could not be read; nothing released")
    elif sampler().alarming:
        held = hour_held(now)
        cands = [s for s in split["released"] if s not in held and s not in want and got.get(s) == "loaded"]
        if cands and not act:
            out.append(f"serving hold: would release {', '.join(cands)} (memory above normal, no work this hour)")
        elif cands:
            gone = screen_window.release_now(plan, cands, "memory above normal, no work request this hour of the day", get, post,
                                             say=lambda m: out.append(m))
            rel.update({s: now for s in gone})
    if act:
        _mark(rel)
    return out


def tick(conn, now: float | None = None, *, act: bool = True, get=None, post=None, sampler=pressure.sample,
         sleep=time.sleep, clock=time.monotonic) -> list[str]:
    """One watchdog wake with no window open: load a stem this module released when a work request has asked for its lane since, and release the stems this hour of the day needs no lane for when memory pressure is above normal. The lines to say. #2322."""
    try:
        wall = time.time if now is None else (lambda: now)
        return _tick(conn, wall(), act, get, post, sampler, sleep, clock, wall)
    except Exception as exc:  # noqa: BLE001 - a hold that fails leaves the pinned set as it is, and says so
        return [f"serving hold: failed ({exc}); the pinned set is left as it is"]
