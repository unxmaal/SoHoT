"""A screen window: the interactive server's pinned models released for a screen that needs more than the free share, then restored (#2045)."""
from __future__ import annotations

import contextlib
import sys
import time

from harness import cuts, demand, gateway_switch, interactive, memory, node_state, router

DRAIN_S = 120.0
IDLE_S = 1800.0
OUT_OR_LOADED = frozenset({"loaded", "unloaded", "sleeping"})
IDLE_ONLY = frozenset({"image"})


class Refused(RuntimeError):
    """The window did not open, or its pinned set was not confirmed back after it."""


def quiet_s(now: float | None = None, conn=None) -> float:
    """Seconds since the last interactive request on a lane pinned here ended: inf when none ran, 0 when unread. #2087."""
    from harness import runs
    now = time.time() if now is None else now
    try:
        with runs.store(conn) as c:
            split = demand.hold_split(c, interactive.read(), now)
            if split is not None and split["released"] and not split["held"]:
                return float("inf")
            last = interactive.last_request(c, now=now)
    except Exception as exc:  # noqa: BLE001 - an unread history never releases the pinned set
        print(f"window: the interactive requests could not be read ({exc}); the pinned set stays", file=sys.stderr)
        return 0.0
    return float("inf") if last is None else max(now - last, 0.0)


def hour_keep(keep=(), now: float | None = None, conn=None) -> set[str]:
    """`keep` plus the pinned stems held through this hour of the day by the lanes' work requests or reloaded for one this hour; unread history adds none. #2322."""
    from harness import runs, serving_hold
    try:
        with runs.store(conn) as c:
            split = demand.hold_split(c, interactive.read(), now)
    except Exception as exc:  # noqa: BLE001 - an unread history holds nothing extra, and says so
        print(f"window: the hourly request history could not be read ({exc}); no lane is held by the hour", file=sys.stderr)
        return set(keep)
    return set(keep) | set((split or {}).get("held") or []) | serving_hold.hour_held(now)


def idle(need_gb: float, now: float | None) -> bool:
    quiet = quiet_s(now)
    if quiet < IDLE_S:
        cuts.cut("sweep_window_idle", f"a {need_gb:.1f} GiB load: the last interactive request ended {quiet:.0f} s ago",
                 value=IDLE_S, kept=0, dropped=1)
        return False
    return True


def wanted(need_gb: float | None, now: float | None = None, landing: float = 0.0, modality: str | None = None) -> bool:
    """Whether a refused load of `need_gb` fits once the pinned set is released, by the memory then free less what a fetch still to land takes: when only the pins hold it back, else when the set sat idle IDLE_S; an IDLE_ONLY modality takes it only then. #2087, #2161, #2202, #2237."""
    if not isinstance(need_gb, (int, float)) or need_gb <= 0:
        return False
    if memory.held_back(need_gb):
        return memory.can_load(need_gb, landing)[0] == "window" and (modality not in IDLE_ONLY or idle(need_gb, now))
    room = memory.room_gb() - landing
    if need_gb <= room + 1e-9 or need_gb > room + memory.pinned_gb() + 1e-9:
        return False
    return idle(need_gb, now)


def still_short(need_gb: float | None) -> str:
    """Why `need_gb` does not fit with the pinned set released, '' when it does: the question `wanted` asked before the fetch. #2174."""
    ok, why = memory.released_fits(need_gb)
    return "" if ok else f"still short with the pinned set released: {why}"


def status(plan: dict, get=None) -> tuple[str, dict | None]:
    """(server base, stem -> status), statuses None when the interactive server does not answer."""
    from harness import serving
    base = serving.bare(str(plan.get("url") or interactive.url()))
    return base, router.statuses(interactive._ask(base, get), base=base)


def poster(base: str, post=None):
    secret = interactive.key()
    return post or (lambda p, b: router._post(p, b, base, **({"key": secret} if secret else {})))


def restore(plan: dict, get=None, post=None, sleep=time.sleep, clock=time.monotonic, released=(),
            errors: dict | None = None) -> list[str]:
    """Load the pinned set back and wait for it; the stems not loaded once WARM_WAIT_S is spent, each with the server's answer in `errors`. A `released` one, not yet seen gone, counts only once loaded after the router showed it gone. #2093."""
    stems = sorted({e["stem"] for e in (plan.get("lanes") or {}).values()})
    end, asked, released = clock() + interactive.WARM_WAIT_S, set(), set(released)
    errors = {} if errors is None else errors
    while True:
        base, got = status(plan, get)
        missing = [s for s in stems if (got or {}).get(s) != "loaded" or (s in released and s not in asked)]
        if not missing:
            return []
        want = [s for s in missing if got is not None and got.get(s) not in router.RESIDENT and s not in asked]
        if want:
            asked.update(interactive.load(want, base, poster(base, post), errors))
        if clock() >= end:
            for stem in missing:
                errors.setdefault(stem, "router status " + (str((got or {}).get(stem)) if got is not None else "unreadable"))
            return missing
        sleep(interactive.WARM_POLL_S)


def _resident(plan: dict, stems, get=None, sleep=time.sleep, clock=time.monotonic) -> list[str]:
    """Wait up to DRAIN_S for the router to show each of `stems` gone, since an unload answers before it lands. #2093."""
    end = clock() + DRAIN_S
    while True:
        _, got = status(plan, get)
        held = [s for s in stems if got is None or got.get(s) in router.RESIDENT]
        if not held or clock() >= end:
            return held
        sleep(interactive.WARM_POLL_S)


def _unrestored(missing: list[str], why: str, say, errors: dict | None = None) -> None:
    from harness import monitor
    text = f"{', '.join(missing)} did not load back on the interactive server after {why}"
    if errors:
        text += ": " + "; ".join(f"{s}: {str(errors[s])[:100]}" for s in missing if s in errors)
    say(f"   WARN window: NOT restored: {text}")
    try:
        monitor.alert("service", {"MONIT_SERVICE": "interactive", "MONIT_DESCRIPTION": text[:400]})
    except Exception as exc:  # noqa: BLE001 - an alert that fails never hides the WARN
        say(f"   WARN window: the alert could not be sent: {exc}")


def _restored(say) -> None:
    """Close the open 'did not load back' alert: this window put the pinned set back. #2274."""
    from harness import monitor
    try:
        if monitor.open_failure("interactive"):
            monitor.alert(monitor.RECOVERED, {"MONIT_SERVICE": "interactive", "MONIT_EVENT": "restored",
                                              "MONIT_DESCRIPTION": "a later window restored the pinned set"})
    except Exception as exc:  # noqa: BLE001 - closing an alert never fails the window
        say(f"   WARN window: the recovery could not be recorded: {exc}")


def _grantable(hold_s: float | None, keep=(), get=None) -> tuple[str, dict, list[str], str, dict | None]:
    """(why a window could not open now or "", the plan, its stems, the server base, its statuses). Changes nothing."""
    if not hold_s:
        return "no engine bounds the screen, so the window could not be given an end", {}, [], "", None
    plan = interactive.read()
    stems = sorted({e["stem"] for e in (plan.get("lanes") or {}).values()})
    base, got = status(plan, get)
    if not [s for s in stems if s not in set(keep)] or not base:
        return "nothing is pinned here to release", plan, stems, base, got
    if got is None:
        return "the interactive server's status is unreadable, so the pinned set's restore could not be confirmed", plan, stems, base, got
    stuck = next((s for s in stems if got.get(s) not in OUT_OR_LOADED), None)
    if stuck:
        return f"the pinned set is not all loaded now ({stuck} is {got.get(stuck)}; {got}), so its restore could not be confirmed", plan, stems, base, got
    return "", plan, stems, base, got


def all_loaded(get=None) -> bool:
    """True when every pinned stem is loaded on the interactive server now: whether a window's restore landed. #2426."""
    plan = interactive.read()
    _, got = status(plan, get)
    return got is not None and all(got.get(e["stem"]) == "loaded" for e in (plan.get("lanes") or {}).values())


def refusal(hold_s: float | None, keep=(), get=None) -> str:
    """Why a window of `hold_s` would be refused now, "" when it would open: asked before a candidate is fetched for it. #2127."""
    return _grantable(hold_s, hour_keep(keep), get)[0]


def release_now(plan: dict, stems, why: str, get=None, post=None, say=print) -> list[str]:
    """Unload `stems` from the interactive server at once, none when a request is in flight on them; the ones it took. #2322."""
    from harness import serving
    base = serving.bare(str(plan.get("url") or interactive.url()))
    ask = interactive._ask(base, get) or (lambda path: router._get(path, base))
    if not stems or node_state._busy(ask, stems) != 0:
        return []
    return router.release(stems, why, get=interactive._ask(base, get), post=poster(base, post), keep=set(), say=say,
                          base=base, proven_idle=True)


@contextlib.contextmanager
def opened(hold_s: float | None, why: str, *, keep=(), get=None, post=None, sleep=time.sleep, clock=time.monotonic,
           say=print, now: float | None = None, wall=None):
    """Send interactive work to a node or the cloud, release the pinned set but `keep` for at most `hold_s`, then put it back."""
    wall = wall or (time.time if now is None else (lambda: now))
    now = wall() if now is None else now
    keep = hour_keep(keep, now)
    refused, plan, stems, base, _ = _grantable(hold_s, keep, get)
    if refused:
        raise Refused(refused)
    gone = [s for s in stems if s not in set(keep)]
    interactive.keep_in_window([s for s in stems if s not in gone])
    gateway_switch.start_drain(time.time() + DRAIN_S + float(hold_s) + interactive.WARM_WAIT_S, node=interactive.WINDOW)
    missing: list[str] = []
    released: list[str] = []
    errors: dict = {}
    from harness import serving_hold
    watch = serving_hold.Watcher(plan, gone, [s for s in stems if s not in gone], get=get, post=post, sleep=sleep, clock=clock,
                                 wall=wall, say=say)
    try:
        ask = interactive._ask(base, get) or (lambda path: router._get(path, base))
        start, busy = clock(), node_state._busy(ask, gone)
        while busy != 0 and clock() - start < DRAIN_S:
            sleep(interactive.WARM_POLL_S)
            busy = node_state._busy(ask, gone)
        if busy != 0:
            cuts.cut("screen_window_drain", f"{why}: interactive requests still in flight", kept=0, dropped=1)
            raise Refused(f"the interactive server still had {'unknown' if busy is None else busy} request(s) "
                          f"in flight after {DRAIN_S:g} s")
        unloaded = router.release(gone, why, get=interactive._ask(base, get), post=poster(base, post), keep=set(),
                                  say=say, base=base, proven_idle=True)
        released = unloaded
        kept = _resident(plan, gone, get, sleep, clock)
        released = [s for s in released if s in kept]
        if kept:
            raise Refused(f"{', '.join(kept)} stayed resident on the interactive server")
        say(f"   window: released {', '.join(gone)} for at most {float(hold_s):.0f} s; interactive work goes to "
            f"a node or the cloud")
        watch.start()
        yield gone
    finally:
        watch.stop()
        missing = restore(plan, get, post, sleep, clock, released=[s for s in released if s not in watch.reloaded], errors=errors)
        gateway_switch.stop_drain(node=interactive.WINDOW)
        interactive.keep_in_window(None)
        if missing:
            _unrestored(missing, why, say, errors)
        else:
            say(f"   window: restored {', '.join(gone)}")
            _restored(say)
    if missing:
        raise Refused(f"{', '.join(missing)} did not load back in {interactive.WARM_WAIT_S:g} s")


@contextlib.contextmanager
def idle_release(hold_s: float | None, why: str, keep=(), *, now: float | None = None, say=print, **kw):
    """A sweep step's window: the pinned set but `keep` released when no interactive request ran in IDLE_S, else nothing released. #2087."""
    plan, keep = interactive.read(), hour_keep(keep, now)
    gone = {e["stem"] for e in (plan.get("lanes") or {}).values()} - set(keep)
    if not hold_s or hold_s <= 0 or not gone or not interactive.reserved_bytes():
        yield []
        return
    quiet = quiet_s(now)
    if quiet < IDLE_S:
        cuts.cut("sweep_window_idle", f"{why}: the last interactive request ended {quiet:.0f} s ago", value=IDLE_S,
                 kept=0, dropped=1)
        say(f"   window: the last interactive request ended {quiet:.0f} s ago, under {IDLE_S:g} s; the pinned set stays")
        yield []
        return
    with contextlib.ExitStack() as stack:
        try:
            got = stack.enter_context(opened(hold_s, why, keep=keep, say=say, now=now, **kw))
        except Refused as exc:
            say(f"   window: not opened: {exc}")
            got = []
        yield got
