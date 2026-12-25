"""Each night's measure queue rebuilt from the store as of that night, in survivors order and by gain, walked against its ceiling (#1315)."""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

from harness import ceiling, measure_gain, model_cost, nonmodel_share, power, queue_value
from harness import memory_store as ms

DAY = 86400.0
_START = re.compile(r"(\d{8}-\d{6})-adopt-")


def started_at(path: str) -> float | None:
    """When a measurement began, from its out dir's name; None for a path no measure step wrote."""
    m = _START.search(path or "")
    return time.mktime(time.strptime(m.group(1), "%Y%m%d-%H%M%S")) if m else None


def survivors_at(conn, at: float) -> list[dict]:
    """Proposals whose newest verdict before `at` is a passed screen, newest first, as the measure step read them then."""
    rows = conn.execute(
        "SELECT p.name, p.lane, p.attaches_to, v.detail FROM proposals p JOIN verdicts v ON v.id = "
        "(SELECT MAX(w.id) FROM verdicts w WHERE w.proposal_id = p.id AND w.decided_at < ?) "
        "WHERE v.tier = ? AND v.outcome = 'screened' ORDER BY v.id DESC", (at, ms.SCREEN)).fetchall()
    return [dict(r) for r in rows]


def held_at(conn, at: float) -> list[dict]:
    """Pauses begun before `at` and not yet decided then, oldest first: the step resumes these before anything new."""
    from harness import adopt
    out, seen = [], set()
    for r in conn.execute("SELECT proposal, challenger, lane, out, state FROM paused_runs ORDER BY id DESC"):
        name = r["proposal"] or r["challenger"]
        began = started_at(r["out"])
        if name in seen or began is None or began >= at:
            continue
        seen.add(name)
        decided = conn.execute(
            "SELECT 1 FROM verdicts v JOIN proposals p ON p.id = v.proposal_id WHERE p.name = ? AND v.tier = ? "
            "AND v.decided_at >= ? AND v.decided_at < ? LIMIT 1", (name, adopt.TIER, began, at)).fetchone()
        if r["state"] != "stale" and decided is None:
            out.append({"name": name, "lane": r["lane"]})
    return out[::-1]


def measured(conn, since: float, until: float) -> list[dict]:
    """What the measure step worked on between `since` and `until`, in order: fresh starts by out dir, resumes by pause or verdict."""
    got: dict = {}
    for name, lane, path, at, how in conn.execute(
            "SELECT proposal, lane, out, paused_at, 'paused' FROM paused_runs UNION ALL "
            "SELECT p.name, u.lane, u.path, v.decided_at, 'decided' FROM verdicts v "
            "JOIN proposals p ON p.id = v.proposal_id JOIN runs u ON u.id = v.run_id WHERE v.tier = 'adopt'"):
        began = started_at(path)
        if began is not None and since <= began < until:
            at, how = began, "fresh"
        elif at is None or not since <= float(at) < until:
            continue
        else:
            # A resumed slice ran up to one budget before it paused or was decided.
            at = max(since, float(at) - power.BUDGET_MIN * 60)
        if name not in got or at < got[name]["at"]:
            got[name] = {"at": at, "name": name, "lane": lane, "how": how}
    return sorted(got.values(), key=lambda r: r["at"])


def owed_at(conn, at: float) -> list[dict]:
    """Proposals whose newest adopt verdict before `at` is a repo-lane win: owed their code comparison that night."""
    from harness import adopt, lanes, repo_gate
    rows = conn.execute(
        "SELECT p.name, p.lane, p.attaches_to FROM proposals p JOIN verdicts v ON v.id = "
        "(SELECT MAX(w.id) FROM verdicts w WHERE w.proposal_id = p.id AND w.decided_at < ?) "
        "WHERE v.outcome = 'measured' AND v.tier = ? AND v.lane = ? ORDER BY v.id",
        (at, adopt.TIER, repo_gate.GATE)).fetchall()
    return [{"name": r["name"], "lane": repo_gate.GATED[0], "attaches_to": r["attaches_to"]} for r in rows
            if any(lanes.serves(r["lane"], g) for g in repo_gate.GATED)]


def queue(conn, rows: list[dict], held: list[dict], want: str = "", now: float | None = None,
          gate: bool | None = None) -> list[dict]:
    """Families, the slot (memory unchecked), pauses, repo rows on `rows`; a row the gate holds that night is left out."""
    from harness import family, repo_gate
    st = family.standing(conn)
    ordered, _, _ = family.reserve(family.measure_order(rows, st), st, now=now, fits=lambda r: (True, ""))
    names = {r["name"] for r in held}
    got = repo_gate.order(held + [r for r in ordered if r.get("name") not in names], conn, want, on=gate, before=now)
    return [r for r in got if not (gate and repo_gate.needs(conn, r, want, before=now))]


def walk(rows: list[dict], window_s: float, price) -> tuple[list[dict], list[dict]]:
    """(taken, cut): each row takes min(its minutes, one slice) of what is left, an unpriced or zero-minute row a slice."""
    slice_s, left, taken, cut = power.BUDGET_MIN * 60, window_s, [], []
    for r in rows:
        if left <= 0:
            cut.append(r)
            continue
        mins = price(r)
        spend = min(slice_s, mins * 60 if mins else slice_s, left)
        left -= spend
        taken.append({**r, "spend_s": spend})
    return taken, cut


def shared(rows: list[dict], window_s: float, price, share: float | None = None, cap: bool = True, weigh=None,
           exempt=()) -> "nonmodel_share.Plan":
    """`rows` with the non-model candidates' share of `window_s` at the head, `price(row)` its minutes; `cap`, models keep to the rest."""
    return nonmodel_share.reserve(rows, window_s, price, share, cap=cap, weigh=weigh, exempt=exempt)


OLD_SHARE = 0.25


def nights(now: float, days: int, hour: int) -> list[float]:
    """Sweep starts at `hour` local on each of the last `days` evenings, oldest first, all before `now`."""
    today = datetime.fromtimestamp(now).replace(hour=hour, minute=0, second=0, microsecond=0)
    starts = [(today - timedelta(days=d)).timestamp() for d in range(days + 1)]
    return sorted(s for s in starts if s + power.SWEEP_CEILING_H * 3600 <= now)[-days:]


def replay(conn, days: int, *, now: float | None = None, want: str = "", hour: int | None = None) -> list[dict]:
    """Per night: the queue it faced, both orders walked against its measure window, and what it measured; a night that
    measured in the repo lane replays with the repo gate on."""
    from harness import ceiling, heartbeat, repo_gate
    from harness.commands import measure as measure_cmd
    now = time.time() if now is None else now
    hour = heartbeat.discover_hours()[0] if hour is None else hour
    out = []
    for start in nights(now, days, hour):
        end = start + power.SWEEP_CEILING_H * 3600
        began = measured(conn, start, end + 3600)
        at = began[0]["at"] if began else start + power.SWEEP_CEILING_H * 3600 * ceiling.SCREEN_FRACTION
        gate = any(b["lane"] == "repo" for b in began) or None
        rows = [r for r in survivors_at(conn, at) if measure_cmd.takes(r, want)]
        names = {r["name"] for r in rows}
        rows += [r for r in owed_at(conn, at) if gate and r["name"] not in names and measure_cmd.takes(r, want)]
        ctx = measure_gain.context(conn, before=at)

        def gated(r, at=at):
            return bool(gate) and repo_gate.needs(conn, r, want, before=at)
        by_gain, gains = measure_gain.order(conn, rows, want, ctx=ctx, gated=gated)
        by_gain, gains, _ = queue_value.floor(by_gain, gains)
        held = [r for r in held_at(conn, at) if measure_cmd.takes(r, want)]

        def price(r, ctx=ctx):
            return measure_gain.score(ctx, r, want).minutes
        def weigh(r, ctx=ctx):
            got = measure_gain.score(ctx, r, want)
            return model_cost.weigh_spec(conn, r.get("name", ""), got.minutes, got.posterior, bounded=got.bounded)
        orders, plans = {}, {}
        window = max(0.0, end - at)
        for label, got in (("survivors", rows), ("gain", by_gain), ("old", by_gain), ("share", by_gain)):
            line_up = queue(conn, got, held, want, now=at, gate=gate)
            if label == "old":
                plans[label] = shared(line_up, window, price, OLD_SHARE, cap=False)
                line_up = plans[label].queue
            elif label == "share":
                plans[label] = shared(line_up, window, price, weigh=weigh, exempt={r["name"] for r in held})
                line_up = plans[label].queue
            taken, cut = walk(line_up, window, price)
            orders[label] = {"taken": taken, "cut": cut}
        out.append({"start": start, "measure_at": at, "window_s": window, "queued": len(rows),
                    "held": [r["name"] for r in held], "began": began, "gains": gains, "plan": plans["share"],
                    "old_plan": plans["old"], **orders})
    return out


def _minutes(rows) -> str:
    """GPU-minutes each lane takes in `rows`, most first."""
    got: dict = {}
    for r in rows:
        got[r.get("lane", "")] = got.get(r.get("lane", ""), 0.0) + r.get("spend_s", 0.0) / 60
    return ", ".join(f"{k} {v:.0f}" for k, v in sorted(got.items(), key=lambda kv: -kv[1])) or "-"


def split(rows) -> dict:
    """Seconds `rows` take by candidate kind: harness, method, model."""
    got: dict = {}
    for r in rows:
        kind = nonmodel_share.kind_of(r) or "model"
        got[kind] = got.get(kind, 0.0) + r.get("spend_s", 0.0)
    return got


def _split(rows) -> str:
    got = split(rows)
    total = sum(got.values())
    return ", ".join(f"{k} {v / 60:.0f} min ({v / total:.0%})" for k, v in sorted(got.items(), key=lambda kv: -kv[1])) if total else "-"


def _names(rows, n=None) -> str:
    got = [f"{r['name']} ({r.get('lane', '')}{', %dm' % round(r['spend_s'] / 60) if 'spend_s' in r else ''})"
           for r in rows[:n]]
    return "; ".join(got) or "-"


def report(conn, days: int, *, now: float | None = None, want: str = "", head: int = 5) -> list[str]:
    """Lines for `soh measure-order --replay`: per night, what each order starts and what the ceiling cuts."""
    lines = [f"replay of {days} night(s): survivors as of each night's first measurement, ordered newest screen "
             f"first (the order before #1315), by gain per GPU-minute (as of that night's evidence), with the {OLD_SHARE:g} "
             f"non-model share held and the rest handed to models (old, #2511), and with the majority non-model share "
             f"and models capped and weighed by cost (share, #2576), each walked against the "
             f"window to the {power.SWEEP_CEILING_H:g} h ceiling at up to {power.BUDGET_MIN:g} min a measurement; "
             f"cost from today's stored seconds per call"]
    for n in replay(conn, days, now=now, want=want):
        when = time.strftime("%Y-%m-%d", time.localtime(n["start"]))
        lines.append(f"\n{when}: measure from {time.strftime('%H:%M', time.localtime(n['measure_at']))}, "
                     f"{n['window_s'] / 60:.0f} min to the ceiling; {n['queued']} survivor(s), "
                     f"{len(n['held'])} paused")
        lines.append(f"  measured:       {_names(n['began'])}")
        lines += [f"  {line}" for line in n["plan"].lines()]
        for label in ("survivors", "gain", "old", "share"):
            if label not in n:
                continue
            o = n[label]
            lines.append(f"  {label + ' order:':<15} {_names(o['taken'], head or None)}")
            lines.append(f"  {'minutes:':<15} {_minutes(o['taken'])}")
            lines.append(f"  {'split:':<15} {_split(o['taken'])}")
            lines.append(f"  {'cut:':<15} {len(o['cut'])}: {_names(o['cut'], head or None)}")
    return lines


def today(conn, want: str = "", head: int = 0) -> list[str]:
    """Lines for `soh measure-order`: today's survivors by gain per GPU-minute, each key and its evidence."""
    from harness.commands import measure as measure_cmd
    rows = [r for r in survivors_at(conn, time.time()) if measure_cmd.takes(r, want)]
    ctx = measure_gain.context(conn)
    ordered, gains = measure_gain.order(conn, rows, want, ctx=ctx)
    ordered, gains, dropped = queue_value.floor(ordered, gains)
    window = power.SWEEP_CEILING_H * 3600 * (1 - ceiling.SCREEN_FRACTION)

    def weigh(r):
        got = measure_gain.score(ctx, r, want)
        return model_cost.weigh_spec(conn, r.get("name", ""), got.minutes, got.posterior, bounded=got.bounded)
    plan = shared(ordered, window, lambda r: measure_gain.score(ctx, r, want).minutes, weigh=weigh)
    place = {id(r): i for i, r in enumerate(plan.queue)}
    ranked = sorted(zip(ordered, gains), key=lambda p: place.get(id(p[0]), len(place)))
    kinds = {id(r): kind for r, kind, _ in plan.reserved}
    held = {id(r): "refused" for r, _ in plan.refused} | {id(r): "past the model cap" for r in plan.past_cap}
    out = plan.lines()
    out += [f"{i + 1:>3}. {'[reserved ' + kinds[id(r)] + '] ' if id(r) in kinds else ''}{'[' + held[id(r)] + '] ' if id(r) in held else ''}{g.line()}"
            for i, (r, g) in enumerate(ranked[:head or None])]
    return out + [f"dropped, {queue_value.BELOW_FLOOR} of {queue_value.MIN_KEY_PER_H:g}/h: {g.line()}" for g in dropped]
