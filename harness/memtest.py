"""One night's measure of whether a fetched model file in the page cache blocks a screen of its own size (#2246)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from harness import pressure

#: Seconds the pinned set may stay released for the fetch, on top of the screen's own deadline.
FETCH_HOLD_S = 3600.0
#: Seconds between samples while the screen runs.
SAMPLE_EVERY_S = 15.0
#: Swap growth in GiB, from the first sample to the worst one, that still counts as none.
SWAP_GROWTH_NONE_GIB = 1.0

DEFAULT_REPO = "Qwen/Qwen-Image-2.1"
GIB = 1024 ** 3


def _gb(pages: int, page: int) -> float:
    return round(pages * page / GIB, 2)


def vm_fields(text: str) -> dict[str, float]:
    """free, inactive, speculative, purgeable, file-backed and anonymous GiB out of vm_stat output."""
    page, counts = 16384, {}
    for line in text.splitlines():
        if "page size of" in line:
            digits = [w for w in line.split() if w.isdigit()]
            page = int(digits[0]) if digits else page
        key, _, value = line.partition(":")
        value = value.strip().rstrip(".")
        if value.isdigit():
            counts[key.strip()] = int(value)
    names = {"free_gb": "Pages free", "inactive_gb": "Pages inactive", "speculative_gb": "Pages speculative",
             "purgeable_gb": "Pages purgeable", "file_cache_gb": "File-backed pages", "anonymous_gb": "Anonymous pages",
             "compressor_gb": "Pages occupied by compressor"}
    out = {k: _gb(counts[v], page) for k, v in names.items() if v in counts}
    if "free_gb" in out and "inactive_gb" in out:
        out["free_plus_inactive_gb"] = round(out["free_gb"] + out["inactive_gb"], 2)
    return out


def swap_used_gb(text: str) -> float | None:
    """GiB in use out of `sysctl vm.swapusage`, None when it does not say."""
    m = re.search(r"used\s*=\s*([\d.]+)([MG])", text)
    if not m:
        return None
    return round(float(m.group(1)) / (1024 if m.group(2) == "M" else 1), 3)


def snapshot(label: str, started: float, clock: Callable[[], float] = time.monotonic,
             sysctl=pressure._sysctl, vm_stat=pressure._vm_stat) -> dict:
    """One reading of the machine's memory: pressure level, swap in use, free and inactive pages, the file cache."""
    got = pressure.sample(sysctl=sysctl, vm_stat=vm_stat, linux=dict)
    return {"label": label, "t_s": round(clock() - started, 1), "pressure_level": got.level,
            "free_pct": got.free_pct, "swapouts": got.swapouts, "swap_used_gb": swap_used_gb(sysctl("vm.swapusage")),
            **vm_fields(vm_stat())}


def reading(samples: list[dict], completed: bool) -> dict:
    """What the samples say: worst pressure level, swap growth from the first sample, and whether the screen ran clean."""
    levels = [s["pressure_level"] for s in samples if s.get("pressure_level") is not None]
    swap_gbs = [s["swap_used_gb"] for s in samples if s.get("swap_used_gb") is not None]
    growth = round(max(swap_gbs) - swap_gbs[0], 3) if swap_gbs else None
    worst = max(levels) if levels else None
    quiet = growth is not None and growth < SWAP_GROWTH_NONE_GIB and worst is not None and worst <= pressure.NORMAL
    return {"worst_pressure_level": worst, "swap_growth_gb": growth,
            "cache_blocks_screen": not (completed and quiet) if samples else None}


@dataclass
class Steps:
    """What a run touches; the live ones come from live_steps, the tests pass fakes."""
    sample: Callable[[str], dict]
    plan: Callable[[str], dict]
    quiet_s: Callable[[], float]
    window: Callable[[float, str], Any]
    held: Callable[[float], Any]
    on_disk: Callable[[str], bool]
    fetch: Callable[[str], str]
    screen: Callable[[dict, float, Callable[[], None]], dict]
    pins_back: Callable[[], bool]
    cleanup: Callable[[str], None]
    write: Callable[[dict], str]
    idle_s: float
    deadline_s: Callable[[dict], float | None]


def run(repo: str, st: Steps, now: Callable[[], float] = time.time) -> dict:
    """Release the pinned set, fetch `repo`, run a short screen of it, restore the pins; the receipt is written whatever happens."""
    r: dict = {"repo": repo, "started": now(), "samples": [], "steps": [], "released": False, "restored": None,
               "fetched": None, "completed": False, "outcome": "", "error": ""}
    mark = r["steps"].append
    t0 = now()
    try:
        _sequence(r, repo, st, mark)
    except Exception as exc:  # noqa: BLE001 - whatever stopped it is the receipt's error, after the pins are back
        r["error"] = f"{type(exc).__name__}: {exc}"
        r["outcome"] = r["outcome"] or "harness_error"
    finally:
        r["wall_s"] = round(now() - t0, 1)
        r.update(reading(r["samples"], r["completed"]))
        try:
            st.cleanup(repo)
            r["cleanup"] = "done"
        except Exception as exc:  # noqa: BLE001 - weights left on disk are the sweep's to find
            r["cleanup"] = f"failed: {exc}"
        r["receipt"] = st.write(r)
    return r


def _sequence(r: dict, repo: str, st: Steps, mark) -> None:
    from harness import screen_window
    snap = lambda label: r["samples"].append(st.sample(label))  # noqa: E731
    row = st.plan(repo)
    if row.get("state") == "no-runner":
        r["outcome"], r["error"] = "not_run", f"no runner: {row.get('why_not')}"
        return
    quiet = st.quiet_s()
    if quiet < st.idle_s:
        r["outcome"], r["error"] = "not_run", f"not idle: the last interactive request ended {quiet:.0f} s ago"
        return
    deadline = st.deadline_s(row)
    if not deadline:
        r["outcome"], r["error"] = "not_run", "no engine bounds the screen"
        return
    hold = deadline + FETCH_HOLD_S
    snap("start")
    r["fetched"] = not st.on_disk(repo)
    with st.held(hold):
        try:
            with st.window(hold, f"memory test of {repo} (#2246)"):
                r["released"] = True
                _released(r, repo, st, row, deadline, snap, mark)
        except screen_window.Refused as exc:
            if not r["released"]:
                r["outcome"], r["error"] = "not_run", f"no window: {exc}"
                return
            r["error"] = r["error"] or f"pins not confirmed back: {exc}"
        finally:
            if r["released"]:
                mark("restored")
                r["restored"] = bool(st.pins_back())
                snap("restored")


def _released(r: dict, repo: str, st: Steps, row: dict, deadline: float, snap, mark) -> None:
    """The steps inside the window: fetch, load, the screen."""
    mark("released")
    snap("released")
    why = st.fetch(repo)
    mark("fetched")
    snap("after_fetch")
    if why:
        r["outcome"], r["error"] = "not_run", f"fetch: {why}"
        return
    snap("load")
    mark("screen")
    got = st.screen(row, deadline, lambda: snap("run"))
    r["screen"] = got
    r["completed"] = got.get("returncode") == 0
    r["outcome"] = "completed" if r["completed"] else "screen_failed"
    snap("after_run")


def live_steps(out_dir: Path | None = None) -> Steps:
    """The real fetch, window, screen subprocess and samplers."""
    from harness import disk, fetching, heartbeat, memory_store as ms, paths, screen, screen_window

    store = ms.connect()
    started = time.monotonic()
    run_dir = paths.unused_run(f"memtest-{int(time.time())}")

    def plan(repo: str) -> dict:
        return screen.plan([{"name": repo, "lane": "image"}])[0]

    def fetch(repo: str) -> str:
        return fetching.ensure(store, repo, via="the memory test", tier="fetch")

    def run_screen(row: dict, deadline: float, tick: Callable[[], None]) -> dict:
        outdir = paths.unused_run(f"screen-{int(time.time())}", "-image")
        proc = subprocess.Popen(screen.argv(row, outdir=outdir), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        end = time.monotonic() + deadline
        while proc.poll() is None and time.monotonic() < end:
            time.sleep(SAMPLE_EVERY_S)
            tick()
        timed_out = proc.poll() is None
        if timed_out:
            proc.kill()
        err = (proc.communicate()[1] or "")[-400:]
        return {"returncode": -1 if timed_out else proc.returncode, "timed_out": timed_out, "out": str(outdir), "stderr": err}

    def cleanup(repo: str) -> None:
        store.commit()
        disk.sweep(conn=store, names=[repo], say=lambda line: print(f"   {line.strip()}"))

    def write(receipt: dict) -> str:
        path = run_dir / "memtest.json"
        path.write_text(json.dumps(receipt, indent=2, default=str), encoding="utf-8")
        return str(path)

    def pins_back() -> bool:
        return not screen_window.refusal(1.0).startswith("the pinned set is not all loaded")

    return Steps(sample=lambda label: snapshot(label, started), plan=plan, quiet_s=screen_window.quiet_s,
                 window=lambda hold, why: screen_window.opened(hold, why),
                 held=lambda hold: heartbeat.held("eval", hold, say=lambda m: print(f"   {m}", flush=True)),
                 on_disk=lambda repo: not fetching.missing(repo, store), fetch=fetch, screen=run_screen,
                 pins_back=pins_back, cleanup=cleanup, write=write, idle_s=screen_window.IDLE_S, deadline_s=lambda row: screen.deadline_s(row["candidate"], "image"))


def main(repo: str = DEFAULT_REPO, steps: Steps | None = None, say=print) -> int:
    r = run(repo, steps or live_steps())
    say(f"memtest {repo}: {r['outcome']}; worst pressure {r['worst_pressure_level']}, swap growth {r['swap_growth_gb']} GiB, "
        f"cache blocks screen: {r['cache_blocks_screen']}; receipt {r['receipt']}")
    if r["error"]:
        print(f"memtest: {r['error']}", file=sys.stderr)
    return 0 if r["outcome"] == "completed" and r["restored"] else 1
