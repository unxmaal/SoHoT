"""The status page drawn as tiles, a ratio gauge, a 24 h timeline and a monitor dot grid (#2078)."""
from __future__ import annotations

import html
import math
import re
import time
from datetime import date

OK, WARN, BAD, UNKNOWN = "ok", "warn", "bad", "unknown"
ICON = {OK: "✓", WARN: "!", BAD: "✕", UNKNOWN: "?"}
WORD = {OK: "OK", WARN: "attention", BAD: "failing", UNKNOWN: "unknown"}
#: Seconds after the last daily dump before the Store tile turns amber; a day's slip is not news. #2078.
BACKUP_STALE_S = 2 * 86400.0
_HOME = re.compile(r"/(?:Users|home)/[^/\s'\"<>]+")
_SHA = re.compile(r"\b([0-9a-f]{8})[0-9a-f]{4,32}\b")
_GAUGE = (-2.0, 1.0)
_LANES = (("deploy", "Deploys"), ("discovery", "Discovery"), ("job", "Jobs"), ("alert", "Alerts"), ("pause", "Pauses"))


def short(text) -> str:
    """Home paths as ~ and shas cut to 8 characters."""
    return _SHA.sub(r"\1", _HOME.sub("~", str(text)))


def esc(text) -> str:
    return html.escape(short(text), quote=True)


def tok(n) -> str:
    if n is None:
        return "n/a"
    for div, unit in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if abs(n) >= div:
            v = n / div
            return f"{v:.1f}{unit}" if v < 10 else f"{v:.0f}{unit}"
    return f"{n:.0f}"


def span(s: float) -> str:
    if s < 3600:
        return f"{max(1, round(s / 60))} min"
    return f"{s / 3600:.0f} h" if s < 172800 else f"{s / 86400:.0f} d"


def ago(t, now: float) -> str:
    if not t:
        return "never"
    s = now - float(t)
    return "just now" if s < 60 else span(s) + " ago"


def stamp(t) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(t))) if t else ""


def hm(t) -> str:
    return time.strftime("%H:%M", time.localtime(float(t))) if t else "?"


def ratio_text(r) -> str:
    if r is None or isinstance(r, bool) or not isinstance(r, (int, float)) or not math.isfinite(r) or r < 0:
        return "n/a"
    if r == 0:
        return "0:1"
    if r >= 1:
        return f"{r:.0f}:1" if abs(r - round(r)) < 0.05 else f"{r:.1f}:1"
    return f"1:{1 / r:.0f}"


def _deploy(d: dict, now: float):
    last = d.get("last") or {}
    if d.get("error"):
        return UNKNOWN, "not read", None
    if d.get("in_progress"):
        return WARN, " ".join(filter(None, ("deploy", str(d["in_progress"].get("id") or ""), "in progress"))), None
    if d.get("failing"):
        return BAD, f"{d['failing']} failed · last {ago(last.get('at'), now)}", last.get("at")
    if d.get("wait"):
        return WARN, f"release waiting {span(d['wait'].get('waited') or 0)}", d["wait"].get("since")
    if not last:
        return UNKNOWN, "history not read" if d.get("why") else "no deploy in 7 days", None
    if d.get("behind"):
        return WARN, f"{d['behind']} commits behind main", last.get("at")
    return OK, f"release {last['id']} · {ago(last.get('at'), now)}", last.get("at")


def _queue(q: dict, now: float):
    from harness import queue_stale
    if q.get("error"):
        return UNKNOWN, "not read", None
    since = q.get("paused_since")
    if q.get("paused"):
        if not since:
            return WARN, "paused", None
        return (BAD if now - since > queue_stale.QUEUE_STALE_S else WARN), f"paused {span(now - since)}", since
    if q.get("why"):
        return UNKNOWN, "jobs not read", None
    run, moved = q.get("running") or [], q.get("last_moved")
    if run:
        return OK, f"running · {q.get('pending') or 0} waiting", moved
    if q.get("pending"):
        return OK, f"{q['pending']} waiting · moved {ago(moved, now)}", moved
    return OK, f"idle · last job {ago(moved, now)}" if moved else "idle · no job yet", moved


def _discovery(disc: dict, now: float):
    from harness.status_page import decision_stalled, discovery_failed, spend_stalled
    if disc.get("error"):
        return UNKNOWN, "not read", None
    nxt = f" · next {hm(disc['next'])}" if disc.get("next") else ""
    st = disc.get("status")
    if st == "stalled":
        return BAD, "stalled" + nxt, disc.get("started")
    if discovery_failed(disc):
        return BAD, f"failed {ago(disc.get('finished'), now)}{nxt}", disc.get("finished")
    sp = disc.get("spend") or {}
    if spend_stalled(sp, now):
        t = sp.get("last_run_at")
        return BAD, "no screen " + (f"in {ago(t, now).removesuffix(' ago')}" if t else "ever") + f" · {sp['waiting']} waiting", t
    if decision_stalled(sp):
        t = sp.get("last_decision_at")
        return BAD, f"no verdict in {sp['cycles_since']} cycles", t
    if disc.get("overdue"):
        return WARN, "overdue" + nxt, disc.get("finished")
    dead = (disc.get("feeds") or {}).get("dead") or []
    if dead:
        return WARN, f"{len(dead)} feed(s) dead: " + ", ".join(f["name"] for f in dead[:3]), disc.get("finished")
    if not st:
        return UNKNOWN, "no heartbeat" + nxt, None
    if st == "finished":
        return OK, f"ran {ago(disc.get('finished'), now)}{nxt}", disc.get("finished")
    return OK, f"{st} · since {ago(disc.get('started'), now).removesuffix(' ago')}", disc.get("started")


def _monitor(mon: dict, now: float):
    if mon.get("error"):
        return UNKNOWN, "not read", None
    checks = mon.get("checks") or []
    bad = [c for c in checks if not c["ok"]]
    if not mon.get("running"):
        return BAD, "monit not running", None
    if bad:
        return BAD, f"{len(bad)} of {len(checks)} checks failing", None
    if not checks:
        return UNKNOWN, "no checks read", None
    head = f"{len(checks)}/{len(checks)} checks OK"
    if not mon.get("current"):
        return WARN, head + " · config stale", None
    if not mon.get("alerting"):
        return WARN, head + " · desktop alerts only", None
    return OK, head, mon.get("last_alert_at")


def _services(sv: dict, now: float):
    if sv.get("error"):
        return UNKNOWN, "not read", None
    nodes, lane = sv.get("nodes") or [], sv.get("lane") or {}
    down = [n for n in nodes if n.get("down_now")]
    if lane.get("generating") is False:
        return BAD, f"{lane.get('lane')} lane cannot generate", None
    if down:
        return BAD, f"{len(down)} of {len(nodes)} nodes down", None
    up = f"{len(nodes)} node{'' if len(nodes) == 1 else 's'} up"
    if lane.get("generating") is None:
        return (OK if nodes else UNKNOWN), up + " · lane unchecked", None
    return OK, up + " · lane generating", None


def _store(s: dict, now: float):
    if not s.get("up"):
        return BAD, "store down", None
    if s.get("error"):
        return UNKNOWN, "not read", None
    b = s.get("backup_at")
    head = f"schema {s.get('schema')} · " + (f"backup {ago(b, now)}" if b else "no backup yet")
    return (WARN if not b or now - b > BACKUP_STALE_S else OK), head, b


TILES = (("Deploy", "deploy", _deploy), ("Queue", "queue", _queue), ("Discovery", "discovery", _discovery),
         ("Monitor", "monitor", _monitor), ("Services", "services", _services), ("Store", "store", _store))


def tiles(r: dict, now: float) -> list[dict]:
    """Each tile's state, headline and the time its headline is about."""
    out = []
    for name, key, fn in TILES:
        state, head, at = fn(r[key], now)
        out.append({"name": name, "key": key, "state": state, "headline": head, "at": at})
    return out


def _badge(state: str) -> str:
    return f"<b class='badge {state}' role='img' aria-label='{WORD[state]}'>{ICON[state]}</b>"


def _when(t, now: float, text: str | None = None) -> str:
    return f"<time title='{stamp(t)}'>{esc(text or ago(t, now))}</time>" if t else esc(text or "never")


def _fold(items, label: str = "details") -> str:
    return f"<details class='raw'><summary>{label}</summary><ul>{''.join(f'<li>{esc(x)}</li>' for x in items)}</ul></details>" if items else ""


def _tile(t: dict, body: list[str], as_of, now: float, more: str = "", raw=()) -> str:
    head = esc(t["headline"])
    if t["at"]:
        head = f"<span title='{stamp(t['at'])}'>{head}</span>"
    return (f"<details class='tile {t['state']}' data-tile='{t['key']}'><summary>{_badge(t['state'])}"
            f"<h2>{esc(t['name'])} <span class='asof'>as of {_when(as_of, now)}</span></h2>"
            f"<p class='head'>{head}</p></summary><ul>{''.join(f'<li>{esc(x)}</li>' for x in body)}</ul>{_fold(raw)}{more}</details>")


def _pos(r: float) -> float:
    lo, hi = _GAUGE
    return max(0.0, min(100.0, (math.log10(r) - lo) / (hi - lo) * 100)) if r and r > 0 else 0.0


def _gauge(h: dict) -> str:
    week, yday = h["week"], h["yesterday"]
    target = week.get("target") or 3.0
    marks = [f"<span class='zone' style='left:{_pos(target):.1f}%'></span>",
             f"<span class='tgt' style='left:{_pos(target):.1f}%'></span>",
             f"<span class='tgtl' style='left:{_pos(target):.1f}%'>target</span>"]
    if yday.get("ratio"):
        marks.append(f"<span class='mk hollow' style='left:{_pos(yday['ratio']):.1f}%' "
                     f"title='{esc(yday['last_day'])} {ratio_text(yday['ratio'])}'></span>")
    if week.get("ratio"):
        marks.append(f"<span class='mk' style='left:{_pos(week['ratio']):.1f}%' "
                     f"title='{week['days']} days {ratio_text(week['ratio'])}'></span>")
    ticks = "".join(f"<span style='left:{_pos(10 ** e):.1f}%'>{ratio_text(10 ** e)}</span>" for e in (-2, -1, 0, 1))
    label = (f"local to cloud tokens on a log scale: {week['days']} days {ratio_text(week.get('ratio'))}, "
             f"yesterday {ratio_text(yday.get('ratio'))}, target {ratio_text(target)}")
    short_by = f" · {target / week['ratio']:.0f}× short" if week.get("ratio") and week["ratio"] < target else ""
    return (f"<div class='gauge' role='img' aria-label='{esc(label)}'><div class='track'>{''.join(marks)}</div>"
            f"<div class='ticks'>{ticks}</div></div>"
            f"<p class='key'><span class='kmk'></span> {week['days']} days {ratio_text(week.get('ratio'))} "
            f"<span class='kmk hollow'></span> yesterday {ratio_text(yday.get('ratio'))} "
            f"<span class='ktgt'></span> target {ratio_text(target)}{short_by}</p>")


def _bars(days: list[dict]) -> str:
    out = ["<div class='bars'>"]
    for key, name, color in (("local", "local", "var(--c1)"), ("cloud", "cloud", "var(--c2)")):
        vals = [d.get(key) for d in days]
        top = max([v for v in vals if v] or [1])
        cols = []
        for d, v in zip(days, vals):
            if v is None:
                cols.append(f"<span class='col none' title='{esc(d['day'])} {name}: no count'></span>")
            else:
                cols.append(f"<span class='col' title='{esc(d['day'])} {name} {tok(v)}'>"
                            f"<i style='height:{max(2.0, v / top * 100):.1f}%;background:{color}'></i></span>")
        total = sum(v for v in vals if v)
        out.append(f"<div class='brow'><span class='bl'><i class='sw' style='background:{color}'></i>{name}"
                   f" <b>{tok(total)}</b></span><span class='cols'>{''.join(cols)}</span></div>")
    labels = "".join(f"<span>{date.fromisoformat(d['day']).strftime('%a')}</span>" for d in days)
    out.append(f"<div class='brow'><span class='bl'></span><span class='cols dl'>{labels}</span></div></div>")
    return "".join(out)


def _causes(causes: list[dict], counted) -> str:
    if not causes or not counted:
        return ""
    colors = ["var(--c3)", "var(--c4)", "var(--c5)"]
    segs, keys = [], []
    for i, c in enumerate(causes):
        color = "var(--other)" if c["term"] == "other" else colors[min(i, len(colors) - 1)]
        share = c["tokens"] / counted
        segs.append(f"<span style='width:{share * 100:.1f}%;background:{color}' "
                    f"title='{esc(c['term'])} {tok(c['tokens'])} ({share:.0%})'></span>")
        keys.append(f"<li><i class='sw' style='background:{color}'></i>{esc(c['term'])} · {tok(c['tokens'])} · {share:.0%}</li>")
    big = max(causes, key=lambda c: c["tokens"])
    return (f"<h3>Cloud {tok(counted)} by cause</h3><p class='big'>largest: <b>{esc(big['term'])}</b> "
            f"{big['tokens'] / counted:.0%}</p><div class='stack'>{''.join(segs)}</div><ul class='keys'>{''.join(keys)}</ul>")


def _ratio(ra: dict, body: list[str], now: float) -> str:
    h = ra.get("headline")
    out = [f"<section class='panel'><h2>Ratio <span class='asof'>as of {_when(ra.get('as_of'), now)}</span></h2>"]
    if h and h["week"].get("ratio") is not None:
        out.append(f"<p class='hero'>{ratio_text(h['week']['ratio'])} <span>local:cloud, {h['week']['days']} days</span></p>")
        out.append(_gauge(h))
    else:
        out.append(f"<p class='head'>{_badge(UNKNOWN)} ratio not read</p>")
    if ra.get("days"):
        out.append("<h3>Tokens per day <span class='asof'>each row on its own scale</span></h3>" + _bars(ra["days"]))
    out.append(_causes(ra.get("causes") or [], ra.get("counted")))
    out.append(f"<details><summary>detail</summary><ul>{''.join(f'<li>{esc(x)}</li>' for x in body)}</ul></details>")
    return "".join(out) + "</section>"


def _timeline(tl: dict, now: float) -> str:
    out = [f"<section class='panel'><h2>Last 24 h <span class='asof'>as of {_when(tl.get('as_of'), now)}</span></h2>"]
    if tl.get("error"):
        return "".join(out) + f"<p class='head'>{_badge(UNKNOWN)} not read</p></section>"
    lo, hi = tl["since"], tl["until"]
    pct = lambda t: max(0.0, min(100.0, (float(t) - lo) / (hi - lo) * 100))  # noqa: E731
    out.append("<div class='tl'>")
    for kind, name in _LANES:
        marks = []
        for e in [e for e in tl.get("events") or [] if e["kind"] == kind]:
            tip = esc(f"{e['label']} · {stamp(e['at'])}")
            if e.get("end"):
                marks.append(f"<span class='bar {e['state']}' style='left:{pct(e['at']):.2f}%;"
                             f"width:{max(0.6, pct(e['end']) - pct(e['at'])):.2f}%' title='{tip}'></span>")
            marks.append(f"<span class='ev {e['state']}' style='left:{pct(e['at']):.2f}%' title='{tip}' "
                         f"aria-label='{tip}'>{ICON[e['state']]}</span>")
        out.append(f"<div class='lane'><span class='ln'>{name}</span><span class='lt'>{''.join(marks)}</span></div>")
    ticks = "".join(f"<span style='left:{i * 25}%'>{'now' if i == 4 else hm(lo + i * (hi - lo) / 4)}</span>" for i in range(5))
    out.append(f"<div class='lane'><span class='ln'></span><span class='lt ax'>{ticks}</span></div></div>")
    return "".join(out) + "</section>"


def _wip(rows: list, words: dict | None = None) -> str:
    """Each lane's models waiting for a full measurement against its limit, in a sentence; the names and the knob sit in details. #2165, #2468."""
    from harness import status_words
    if not rows:
        return ""
    words = words or status_words.wip_words(rows)
    items = "".join(f"<li class='wp{' full' if w['full'] else ''}' data-wip='{esc(w['lane'])}'>{esc(w['text'])}</li>" for w in words["lines"])
    raw = [f"{w['lane']} {'closed' if w['closed'] else str(w['used']) + ' of ' + str(w['limit'])}" for w in rows] + words["details"]
    return f"<p class='nn'>{esc(words['title'])}</p><ul class='fl wip'>{items}</ul>{_fold(raw)}"


def _flow(fl: dict, now: float, needs: list, pn: dict | None = None) -> str:
    """The discovery flow: the seven nodes with in, out and time, an edge count between each, the repeats and the leak markers. #2158."""
    from harness import status_words
    pn = pn or {}
    out = [f"<section class='panel' data-flow='1'><h2>Discovery flow <span class='asof'>as of {_when(fl.get('as_of'), now)}"
           f"{' · last ' + span(fl['until'] - fl['since']) if fl.get('since') else ''}</span></h2>"]
    if fl.get("error"):
        return "".join(out) + f"<p class='head'>{_badge(UNKNOWN)} not read</p></section>"
    pitch, bw = 118, 78
    parts = [f"<svg class='flow' viewBox='0 0 {pitch * 6 + bw + 4} 108' role='img' aria-label='discovery flow: counts in and out of each step'>"]
    for i, n in enumerate(fl["nodes"]):
        x = 2 + i * pitch
        t = span(n["seconds"]) if n.get("seconds") else "-"
        again = n.get("redone") or {}
        redo = (f"<text class='sub eg' x='{x + bw / 2}' y='92' text-anchor='middle'>{again.get('gib', 0):g} GiB again, 24 h</text>"
                if n["name"] == "fetch" else "")
        parts.append(f"<g class='nd' data-node='{esc(n['name'])}'><rect x='{x}' y='30' width='{bw}' height='{66 if redo else 58}' rx='6'/>"
                     f"<text x='{x + bw / 2}' y='47' text-anchor='middle' font-weight='700'>{esc(n['name'])}</text>"
                     f"<text x='{x + bw / 2}' y='62' text-anchor='middle'>{n['in']} in, {n['out']} out</text>"
                     f"<text class='sub' x='{x + bw / 2}' y='78' text-anchor='middle'>{esc(t)}</text>{redo}</g>")
    for i, e in enumerate(fl["edges"]):
        x0, rep = 2 + i * pitch + bw, bool(e["repeats"])
        parts.append(f"<g class='edge{' rep' if rep else ''}' data-edge='{esc(e['src'])}-{esc(e['dst'])}'>"
                     f"<line x1='{x0}' y1='59' x2='{x0 + pitch - bw - 5}' y2='59'/>"
                     f"<path d='M{x0 + pitch - bw - 9} 54 L{x0 + pitch - bw - 3} 59 L{x0 + pitch - bw - 9} 64'  fill='none'/>"
                     f"<text x='{x0 + (pitch - bw) / 2}' y='52' text-anchor='middle'>{e['n']}</text>"
                     + (f"<text x='{x0 + (pitch - bw) / 2}' y='80' text-anchor='middle'>x{max(r['n'] for r in e['repeats'])}</text>" if rep else "")
                     + f"<title>{esc(status_words._plural(len(e['repeats']), 'model was', 'models were') + ' handled more than once' if e['repeats'] else 'no repeat')}</title></g>")
    parts.append("</svg>")
    out.append("".join(parts))
    fw = pn.get("flow") or status_words.flow_words(fl)
    out.append("".join(f"<p class='lead{' stuck' if fw['stuck'] else ''}'>{esc(x)}</p>" for x in fw["lead"]) + _fold(fw["details"], "counts per step"))
    out.append(_wip(fl.get("wip") or [], pn.get("wip")))
    keys = [c.get("key", "") for c in needs]

    def link(prefix: str = "", ids=()) -> str:
        want = [f"{prefix}{i}" for i in ids] if ids else [k for k in keys if prefix and k.startswith(prefix)]
        hit = next((k for k in keys if k in want), "")
        return f" <a href='#need-{esc(hit)}'>Needs you</a>" if hit else ""
    rows = []
    for x in status_words.repeat_words(fl["edges"]):
        rows.append(f"<li class='rp' data-repeat='{esc(x['kind'])}'>{esc(x['text'])}{link('job-failed-', x['jobs'])}{_fold(x['details'], 'which models')}</li>")
    for lk in fl["leaks"]:
        rows.append(f"<li class='lk' data-leak='{esc(lk['key'])}'>{esc(status_words.leak_words(lk))}"
                    f"{link(lk.get('need', '')) if lk.get('need') else ''}{_fold([lk['text']])}</li>")
    from harness import refetch
    ref = fl.get("refused") or {}
    if ref.get("n"):
        items = "".join(f"<li data-refused='{esc(x['repo'])}'>{esc(x['repo'])}, {x['gib']:g} GiB, asked for by {esc(x['via'] or '?')}</li>" for x in ref["rows"])
        rows.append(f"<li class='rf' data-refused-n='{ref['n']}'><details><summary>{status_words._plural(ref['n'], 'model was', 'models were')} stopped from downloading again within "
                    f"{refetch.REFETCH_WINDOW_S / 3600:g} h ({ref['gib']:g} GiB not fetched twice)</summary><ul>{items}</ul></details></li>")
    eg = fl.get("egress") or {}
    if eg.get("windows"):
        used = ", ".join(f"{w['name']} {w['used']:g} of {w['cap']:g} GiB ({w['pct']}%)" for w in eg["windows"])
        rows.append(f"<li class='eg' data-egress='{'stopped' if eg.get('stopped') else 'ok'}'>Hugging Face downloads: {esc(used)}"
                    + (f"; {esc(eg['stopped'])}" if eg.get("stopped") else "") + f"{link('', [f'egress-{w['name'].replace(' ', '')}' for w in eg['windows']] + ['egress-stopped'])}</li>")
    out.append(f"<ul class='fl'>{''.join(rows)}</ul>" if rows else "<p class='nn'>No repeats and no leaks.</p>")
    return "".join(out) + "</section>"


def _yield(y: dict, now: float, pn: dict | None = None) -> str:
    """Discovery yield: per lane, GPU hours per decided verdict and per adoption, GiB wasted and the undecided share of measure hours. #2163."""
    from harness import pipeline_yield, status_words
    out = [f"<section class='panel' data-panel='yield'><h2>Discovery yield <span class='asof'>as of {_when(y.get('as_of'), now)}</span></h2>"]
    if y.get("error"):
        return "".join(out) + f"<p class='head'>{_badge(UNKNOWN)} not read</p></section>"
    wins = y.get("windows") or {}
    f = lambda v, spec=".1f": "-" if v is None else format(v, spec)  # noqa: E731
    head = "".join(f"<th>{esc(d)} d GPU hours per verdict</th><th>{esc(d)} d GPU hours per adoption</th><th>{esc(d)} d adopted of plausible</th>" for d in wins)
    rows = []
    for lane in sorted({x["lane"] for w in wins.values() for x in w["lanes"]}):
        cells, red, last = [], False, None
        for w in wins.values():
            x = next((x for x in w["lanes"] if x["lane"] == lane), None)
            cells.append(f"<td>{f(x and x['hours_per_decided'])}</td><td>{f(x and x['hours_per_adoption'])}</td>"
                         f"<td class='pl' data-plausible='{x['plausible'] if x else 0}'>{esc(pipeline_yield.adopted_of(x) if x else '-')}</td>")
            last = x or last
        red = bool(last and last["red"])
        share = "-" if not last or last["undecided_share"] is None else f"{last['undecided_share']:.0%}"
        mark = f"{_badge(BAD)} " if red else ""
        rows.append(f"<tr class='{'bad' if red else ''}' data-lane='{esc(lane)}' data-red='{int(red)}'><th>{esc(lane or '(none)')}</th>{''.join(cells)}"
                    f"<td>{mark}{esc(share)}</td><td>{f(last and last['gib'])} / {f(last and last['wasted_gib'])} ({f(last and last['wasted_undecided_gib'])} undecided, {f(last and last['wasted_again_gib'])} again)</td></tr>")
    span_d = max((int(d) for d in wins), default=0)
    out.append(f"<div class='yt'><table><tr><th>lane</th>{head}<th>{span_d} d measuring time with no verdict</th>"
               f"<th>{span_d} d GiB downloaded / wasted</th></tr>{''.join(rows)}</table></div>")
    yw = (pn or {}).get("yield") or status_words.yield_words(y)
    lead = "".join(f"<p class='lead{' bad' if x['red'] else ''}' data-yield='{esc(x['lane'])}'>{_badge(BAD) + ' ' if x['red'] else ''}{esc(x['text'])}</p>" for x in yw["lines"])
    out[-1] = lead + f"<details class='raw'><summary>full table</summary>{out[-1]}</details>"
    return "".join(out) + "</section>"


def _checks(mon: dict) -> str:
    checks = mon.get("checks") or []
    if not checks:
        return ""
    dots = "".join(f"<span class='chk' title='{esc(c['type'])}: {esc(c['state'])}'>{_badge(OK if c['ok'] else BAD)}"
                   f"{esc(c['check'])}</span>" for c in checks)
    return f"<section class='panel'><h2>Monitor checks</h2><div class='dots'>{dots}</div></section>"


_FSTATE = {"on": "ok", "on demand": "dem", "off": "unknown", "paused": "warn", "parked": "warn", "broken": "bad",
           "unknown": "unknown"}
_FKIND = (("unit", "Units"), ("switch", "Switches"), ("lane", "Lanes"), ("node", "Nodes"), ("engine", "Engines"),
          ("hook", "Hooks"))


def _features(fe: dict, now: float, acts=None, pn: dict | None = None) -> str:
    out = [f"<section class='panel' data-panel='features'><h2>Features <span class='asof'>as of "
           f"{_when(fe.get('as_of'), now)}</span></h2>"]
    if fe.get("error"):
        return "".join(out) + f"<p class='head'>{_badge(UNKNOWN)} not read</p></section>"
    from harness import status_words
    rows = fe.get("rows") or []
    lead = (pn or {}).get("features") or status_words.features_words(fe)
    out.append(f"<p class='lead'>{esc(lead)}</p>" if lead else "")
    rested = [r["name"] for r in rows if r["kind"] == "lane" and r["state"] == "parked"]
    rows = [r for r in rows if not (r["kind"] == "lane" and r["state"] == "parked")]
    for kind, name in _FKIND:
        got = [r for r in rows if r["kind"] == kind]
        if kind == "lane" and rested:
            got_line = f"<p class='head' data-parked='lanes'>{_badge(WARN)} parked: {esc(', '.join(rested))}</p>"
            out.append(got_line)
        if not got:
            continue
        counts = {}
        for r in got:
            counts[r["state"]] = counts.get(r["state"], 0) + 1
        loud = any(r["state"] in ("broken", "paused", "parked", "unknown") for r in got)
        out.append(f"<details class='fg' data-kind='{kind}'{' open' if loud else ''}><summary><b>{name}</b> "
                   + " · ".join(f"{n} {esc(k)}" for k, n in counts.items()) + "</summary><div class='ft'>")
        for r in got:
            when = f" · since {_when(r['since'], now)}" if r.get("since") else ""
            out.append(f"<div class='fr' data-state='{esc(r['state'])}'><span class='fs {_FSTATE.get(r['state'], 'unknown')}'>"
                       f"{esc(r['state'])}</span><span class='fn'>{esc(r['name'])}</span>"
                       f"<span class='fb'>{esc(r['by'])}{when}</span>"
                       + (f"<span class='fa'>{acts(r['kind'], r['name'])}</span>" if acts else "") + "</div>")
        out.append("</div></details>")
    return "".join(out) + "</section>"


def _closed_lanes(lg: dict, now: float, acts=None) -> str:
    """Each lane the power gate closes to challengers, what it needs, the growth issue, and the owner's open-anyway. #2164."""
    out = [f"<section class='panel' data-panel='closed-lanes'><h2>Closed lanes <span class='asof'>as of "
           f"{_when(lg.get('as_of'), now)}</span></h2>"]
    if lg.get("error"):
        return "".join(out) + f"<p class='head'>{_badge(UNKNOWN)} not read</p></section>"
    rows = [(g, False) for g in lg.get("closed") or []] + [(g, True) for g in lg.get("opened") or []]
    down = lg.get("down") or []
    if not rows and not down:
        return "".join(out) + f"<p class='head'>{_badge(OK)} every lane reaches power {lg.get('threshold', 0):.2f}</p></section>"
    out.append(f"<p class='head'>{len(lg.get('closed') or []) + len(down)} closed to challengers: no fetch, no screen, no measure "
               f"under power {lg.get('threshold', 0):.2f} or while the incumbent is down · "
               f"<a href='{esc(lg.get('issue'))}'>holdout growth</a></p><div class='ft'>")
    for d in down:
        out.append(f"<div class='fr' data-lane='{esc(d['lane'])}'><span class='fs bad'>incumbent down</span>"
                   f"<span class='fn'>{esc(d['lane'])}</span><span class='fb'>{esc(d.get('runner') or '?')}: {esc(d.get('why') or '')}"
                   f" · marked <time title='{stamp(d['at'])}'>{esc(ago(d['at'], now))}</time> · a passing reverify clears it</span>"
                   + (f"<span class='fa'>{acts(d['lane'])}</span>" if acts else "") + "</div>")
    for g, anyway in rows:
        need = f"lacks {g['lacks']}" if g.get("lacks") else (
            "no holdout size reaches it" if g.get("more_holdout") is None else
            f"needs {g['more_holdout']} more holdout cases ({g['more_cases']} lane cases)")
        gain = f"+{g['effect']:.2f}" if g.get("unit", "per cell") == "per cell" else f"-{g['effect']:.2f} {esc(g['unit'])}"
        until = f" · open anyway until <time title='{stamp(g['until'])}'>{esc(ago(g['until'], now))}</time>" if anyway else ""
        out.append(f"<div class='fr' data-lane='{esc(g['lane'])}'><span class='fs {'warn' if anyway else 'bad'}'>"
                   f"{'open anyway' if anyway else 'closed'}</span><span class='fn'>{esc(g['lane'])}</span>"
                   f"<span class='fb'>power {g['power']:.2f} at {gain}, {esc(need)}{until}</span>"
                   + (f"<span class='fa'>{acts(g['lane'])}</span>" if acts else "") + "</div>")
    return "".join(out) + "</div></section>"


def _case_supply(lg: dict, now: float) -> str:
    """Per lane with a synthesizer: its power against the supply target, the holdout it still needs, and when the supply step last ran and what it added. #2482."""
    out = [f"<section class='panel' data-panel='case-supply'><h2>Case supply <span class='asof'>as of {_when(lg.get('as_of'), now)}</span></h2>"]
    if lg.get("error"):
        return "".join(out) + f"<p class='head'>{_badge(UNKNOWN)} not read</p></section>"
    if lg.get("supply_error"):
        return "".join(out) + f"<p class='head'>{_badge(UNKNOWN)} not read: {esc(lg['supply_error'])}</p></section>"
    out.append("<div class='ft'>")
    for lane, s in sorted((lg.get("supply") or {}).items()):
        short = s.get("power") is not None and (s.get("more_holdout") is None or s["more_holdout"] > 0)
        ran = (f"last ran <time title='{stamp(s['ran_at'])}'>{esc(ago(s['ran_at'], now))}</time>, added {s.get('added', 0)} case(s)"
               if s.get("ran_at") else "never ran")
        power = (f"power {s['power']:.2f} of {s['target']:.2f}, needs {s.get('more_holdout')} more holdout"
                 if s.get("power") is not None else "not checked yet")
        out.append(f"<div class='fr' data-lane='{esc(lane)}'><span class='fs {'warn' if short else 'ok'}'>{'short' if short else 'at power'}</span>"
                   f"<span class='fn'>{esc(lane)}</span><span class='fb'>{power} · {ran}"
                   f"{' · ' + esc(s['action']) if s.get('action') else ''}</span></div>")
    return "".join(out) + "</div></section>"


def _bottleneck(b: dict, now: float) -> str:
    """One row per lane: what stopped it, the rows that affects, what would relieve it, and where the relief is routed. #2248."""
    out = [f"<section class='panel' data-panel='bottlenecks'><h2>Lane bottlenecks <span class='asof'>as of {_when(b.get('as_of'), now)}</span></h2>"]
    if b.get("error"):
        return "".join(out) + f"<p class='head'>{_badge(UNKNOWN)} not read</p></section>"
    out.append("<div class='ft'>")
    for r in b.get("lanes") or []:
        route = r.get("route") or {}
        link = (f"<a href='{esc(route['url'])}'>holdout growth</a>" if route.get("url") else
                f"Needs you: {esc(route['key'])}" if route.get("kind") == "needs-you" else "")
        drafts = "".join(f"<details><summary>issue draft: {esc(d['title'])}</summary><pre>{esc(d['body'])}</pre></details>"
                         for d in route.get("drafts") or [])
        more = "".join(f" · also {esc(a['constraint'])} {a['count']}" for a in r.get("also") or [])
        out.append(f"<div class='fr' data-lane='{esc(r['lane'])}' data-constraint='{esc(r['constraint'])}'>"
                   f"<span class='fs {'bad' if r['count'] else 'warn'}'>{esc(r['constraint'])}</span><span class='fn'>{esc(r['lane'])}</span>"
                   f"<span class='fb'>{r['count']} of {r['waiting']} waiting: {esc(r['detail'])} · relief: {esc(r['relief'])}{more}"
                   f"{' · ' + link if link else ''}{drafts}</span></div>")
    return "".join(out) + "</div></section>"


_DARK = ("--page:#0d0d0d;--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--grid:#2c2c2a;--axis:#383835;"
         "--ring:rgba(255,255,255,.12);--c1:#3987e5;--c2:#d95926;--c3:#199e70;--c4:#c98500;--c5:#d55181;--other:#5a5955")
CSS = (":root{--page:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--grid:#e1e0d9;--axis:#c3c2b7;"
       "--ring:rgba(11,11,11,.12);--c1:#2a78d6;--c2:#eb6834;--c3:#1baf7a;--c4:#eda100;--c5:#e87ba4;--other:#b5b4ad;"
       "--good:#0ca30c;--warn:#fab219;--bad:#d03b3b;--unk:#898781}"
       f"@media (prefers-color-scheme: dark){{:root:not([data-theme=light]){{{_DARK}}}}}:root[data-theme=dark]{{{_DARK}}}"
       """
*{box-sizing:border-box}
body{background:var(--page);color:var(--ink);font:15px/1.4 system-ui,-apple-system,"Segoe UI",sans-serif;margin:0 auto;max-width:980px;padding:16px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:0}h3{font-size:13px;margin:14px 0 6px;color:var(--ink2)}
.asof{color:var(--ink2);font-weight:normal;font-size:12px}a{color:var(--c1)}
.top{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline;margin-bottom:10px}
.clear{margin:8px 0 14px;font-weight:600;display:flex;gap:8px;align-items:center}
.needs{margin:0 0 14px}.needs h2{font-size:17px;margin:0 0 8px}.count{background:var(--bad);color:#fff;border-radius:10px;padding:1px 8px;font-size:13px}
.need{background:var(--surface);border:1px solid var(--ring);border-left:4px solid var(--bad);border-radius:6px;padding:8px 10px;margin:0 0 8px}
.nh{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center}.nh h3{margin:0;font-size:15px;color:var(--ink);flex:1 1 220px}
.nw{margin:6px 0 0;color:var(--ink2);overflow-wrap:anywhere;font-size:13px}.nf{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center}
.nn{color:var(--ink2);font-size:13px;margin-top:6px}.lead{font-size:15px;margin:8px 0}.lead.stuck,.lead.bad{font-weight:600}.stale{color:var(--bad);font-weight:600}
.tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:0 0 14px;align-items:start}
.tile,.panel{background:var(--surface);border:1px solid var(--ring);border-radius:8px}
.tile{border-left:4px solid var(--st);padding:10px}.tile summary{list-style:none;cursor:pointer;display:grid;grid-template-columns:auto 1fr;gap:2px 8px}
.tile summary::-webkit-details-marker{display:none}.tile h2{align-self:center}.tile .head{grid-column:1/-1;margin:4px 0 0;font-weight:600}
.tile ul,.panel details ul{margin:8px 0 0;padding-left:18px;font-size:13px;color:var(--ink2)}li{overflow-wrap:anywhere}
.tile[open]{grid-column:1/-1}.tile h2 .asof{display:block;margin-top:2px}
@media (min-width:700px){.tiles{grid-template-columns:repeat(3,minmax(0,1fr))}}
.ok{--st:var(--good)}.warn{--st:var(--warn)}.bad{--st:var(--bad)}.unknown{--st:var(--unk)}
.flow{width:100%;height:auto;display:block}.flow text{fill:var(--ink);font-size:11px}.flow .nd rect{fill:var(--surface);stroke:var(--axis)}
.flow .edge line,.flow .edge path{stroke:var(--axis);stroke-width:1.5}.flow .edge.rep line,.flow .edge.rep path{stroke:var(--bad);stroke-width:3.5}
.flow .edge.rep text{fill:var(--bad);font-weight:700}.flow .sub{fill:var(--ink2)}.fl{list-style:none;padding:0;margin:8px 0 0}.fl li{padding:3px 0;font-size:13px}
.fl .rp,.fl .lk{border-left:4px solid var(--bad);padding-left:8px;margin:4px 0}
.yt{overflow-x:auto;margin-top:8px}.yt table{border-collapse:collapse;font-size:13px;width:100%}.yt th,.yt td{padding:3px 8px;text-align:right;border-top:1px solid var(--grid)}.yt th:first-child{text-align:left}.yt tr.bad td,.yt tr.bad th{color:var(--bad);font-weight:600}
.badge{display:inline-grid;place-items:center;width:20px;height:20px;border-radius:50%;background:var(--st);color:#fff;font-size:12px;flex:none}
.badge.warn,.badge.unknown{color:#0b0b0b}
.panel{padding:12px;margin:0 0 14px}.panel summary{cursor:pointer;color:var(--ink2);font-size:13px;margin-top:10px}
.hero{font-size:28px;font-weight:700;margin:6px 0}.hero span{font-size:13px;font-weight:normal;color:var(--ink2)}
.gauge{margin:18px 4px 4px}.track{position:relative;height:10px;background:var(--grid);border-radius:5px}
.zone{position:absolute;top:0;bottom:0;right:0;background:var(--good);opacity:.35;border-radius:0 5px 5px 0}
.tgt{position:absolute;top:-5px;bottom:-5px;width:2px;background:var(--ink);transform:translateX(-1px)}
.tgtl{position:absolute;top:-20px;font-size:11px;color:var(--ink2);transform:translateX(-50%)}
.mk{position:absolute;top:50%;width:14px;height:14px;border-radius:50%;background:var(--c1);border:2px solid var(--surface);transform:translate(-50%,-50%)}
.mk.hollow{background:var(--surface);border:2px solid var(--c1);width:12px;height:12px}
.ticks{position:relative;height:16px;margin-top:4px;font-size:11px;color:var(--ink2)}
.ticks span,.ax span{position:absolute;transform:translateX(-50%);white-space:nowrap}
.ticks span:first-child,.ax span:first-child{transform:none}.ticks span:last-child,.ax span:last-child{transform:translateX(-100%)}
.key{font-size:13px;color:var(--ink2);margin:6px 0 0}
.kmk,.ktgt{display:inline-block;width:10px;height:10px;border-radius:50%;background:var(--c1);vertical-align:-1px;margin-left:6px}
.kmk.hollow{background:none;border:2px solid var(--c1)}.ktgt{width:2px;border-radius:0;height:12px;background:var(--ink)}
.bars{font-size:12px}.brow{display:flex;align-items:flex-end;gap:8px;margin-bottom:4px}
.bl{flex:0 0 92px;color:var(--ink2)}.bl b{color:var(--ink)}
.cols{flex:1;display:flex;gap:2px;height:48px;align-items:flex-end;border-bottom:1px solid var(--axis)}
.cols.dl{height:auto;border:0;color:var(--ink2)}.cols.dl span{flex:1;text-align:center}
.col{flex:1;height:100%;display:flex;align-items:flex-end}.col i{display:block;width:100%;border-radius:4px 4px 0 0}
.col.none{background:repeating-linear-gradient(45deg,transparent 0 4px,var(--grid) 4px 6px)}
.sw{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;vertical-align:-1px}
.big{margin:0 0 6px;font-size:13px}.stack{display:flex;gap:2px;height:16px}.stack span{min-width:2px;border-radius:2px}
.keys{list-style:none;padding:0;margin:6px 0 0;font-size:12px;color:var(--ink2)}.keys li{margin:2px 0}
.tl{font-size:12px}.lane{display:flex;align-items:center;gap:8px;height:24px}.ln{flex:0 0 70px;color:var(--ink2)}
.lt{flex:1;position:relative;height:100%;border-bottom:1px solid var(--grid)}.lt.ax{border:0;color:var(--ink2)}
.ev{position:absolute;top:50%;transform:translate(-50%,-50%);width:16px;height:16px;border-radius:50%;background:var(--st);color:#fff;font-size:10px;display:grid;place-items:center;border:2px solid var(--surface)}
.ev.warn,.ev.unknown{color:#0b0b0b}
.bar{position:absolute;top:50%;height:6px;transform:translateY(-50%);background:var(--st);opacity:.45;border-radius:3px}
.dots{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:6px 12px;font-size:13px}
.fg{margin:8px 0 0}.fg summary{cursor:pointer;font-size:13px;color:var(--ink2)}.fg summary b{color:var(--ink)}
.ft{margin-top:6px;font-size:13px}.fr{display:grid;grid-template-columns:80px minmax(0,1fr);gap:2px 8px;padding:4px 0;border-top:1px solid var(--grid)}
.fs{grid-row:span 2;align-self:start;text-align:center;border-radius:10px;padding:1px 6px;font-size:11px;background:var(--st);color:#fff}
.fs.warn,.fs.unknown{color:#0b0b0b}.dem{--st:var(--c1)}.fn{font-weight:600;overflow-wrap:anywhere}.fb{color:var(--ink2);overflow-wrap:anywhere}
.fa,.jr .fa{display:flex;flex-wrap:wrap;gap:6px;grid-column:2/-1}.fa .act{margin:0}.fa button{padding:4px 10px;font-size:13px}
.rows{margin:8px 0 0;font-size:13px}.jr{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:center;padding:4px 0;border-top:1px solid var(--grid)}
.jt{flex:1 1 220px;overflow-wrap:anywhere;color:var(--ink2)}.jr .fa{grid-column:auto}
@media (min-width:700px){.fr{grid-template-columns:80px 160px minmax(0,1fr) auto}.fs{grid-row:auto}.fa{grid-column:auto}}
.chk{display:flex;gap:6px;align-items:center;overflow-wrap:anywhere}.chk .badge{width:16px;height:16px;font-size:10px}
.pp{margin:10px 0 0;padding-top:6px;border-top:1px solid var(--grid)}.ps{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.ps img,.ps video{width:100%;max-height:320px;object-fit:contain}.ps audio{width:100%}.pp .pb{display:flex;flex-wrap:wrap;gap:6px}.pp .pb .act{margin:6px 0 0}
.pp .pb .on button{border-width:2px}.picks{flex:1 1 100%}
.verdict{font-size:18px;font-weight:600}.need .nw{margin:4px 0}.raw{margin:6px 0 0;font-size:12px;color:var(--ink2)}.raw ul{margin:4px 0;padding-left:18px}
.nownext h3{margin:8px 0 2px;font-size:14px}.nownext ul{margin:0;padding-left:18px}
""")


def _sum(r: dict, now: float) -> dict:
    from harness import status_words
    return r.get("summary") or status_words.summary(r, now)


def _need(c: dict, now: float, tok: str, i: dict | None = None) -> str:
    from harness import owner_actions, status_words
    i = i or status_words.classify(c)
    stopped = f"stopped {span(now - float(c['since']))}" if c.get("since") else "age unknown"
    when = f"<time title='{stamp(c['since'])}'>{esc(stopped)}</time>" if c.get("since") else esc(stopped)
    if c.get("pairs") is not None:
        from harness import status_buttons
        fix = status_buttons.picks(c, tok) if tok else "<span class='nn'>Open this page from a device that may press buttons to pick.</span>"
    elif c.get("fix") and tok:
        fix = "".join(owner_actions.button(f["action"], f["arg"], tok) for f in c["fix"])
    elif c.get("fix"):
        fix = "<span class='nn'>Open this page from a device that may press buttons to fix it here.</span>"
    else:
        fix = ""
    d = i["details"]
    raw = [("id", c["key"]), ("title", d["title"]), ("raw cause", d["raw"]), ("note", d["hint"]), ("source", d["source"])]
    more = "".join(f"<li><b>{esc(k)}</b> {esc(v)}</li>" for k, v in raw if v)
    return (f"<article class='need' id='need-{esc(c['key'])}' data-key='{esc(c['key'])}'><div class='nh'>{_badge(BAD)}<h3>{esc(i['what'])}</h3>"
            f"<span class='asof'>{when}</span></div><p class='nw'><b>Why it matters:</b> {esc(i['why'])}</p>"
            f"<p class='nw'><b>What to do:</b> {esc(i['action'])}</p><div class='nf'>{fix}</div>"
            f"<details class='raw'><summary>details</summary><ul>{more}</ul></details></article>")


def _band(r: dict, now: float, tok: str) -> str:
    """The verdict, what is broken for users, what the owner must do (ranked) and the stops that clear on their own. #2188, #2464."""
    s = _sum(r, now)
    cond = {c["key"]: c for c in r.get("needs_you") or []}
    draw = lambda rows: "".join(_need(cond[i["key"]], now, tok, i) for i in rows if i["key"] in cond)  # noqa: E731
    users, owner, rest = s["users"], s["owner"], s["machine"]
    held = (f"<details class='fg' data-stopped='{len(rest)}'><summary><b>{len(rest)}</b> stopped and will clear on their own</summary>"
            f"{draw(rest)}</details>") if rest else ""
    head = f"<p class='clear verdict' data-state='{s['state']}'>{_badge(s['state'])} {esc(s['headline'])}</p>"
    n = len(users) + len(owner)
    if not n:
        return f"<section class='needs ok' data-needs='0'>{head}{held}</section>"
    broke = f"<h2>Broken for users <span class='count'>{len(users)}</span></h2>{draw(users)}" if users else ""
    mine = f"<h2>Needs you <span class='count'>{len(owner)}</span></h2>{draw(owner)}" if owner else ""
    return f"<section class='needs' data-needs='{n}' aria-live='polite'>{head}{broke}{mine}{held}</section>"


def _now_next(r: dict, now: float) -> str:
    s = _sum(r, now)
    block = lambda title, rows: f"<h3>{title}</h3><ul>{''.join(f'<li>{esc(x)}</li>' for x in rows)}</ul>" if rows else ""  # noqa: E731
    return f"<section class='panel nownext' data-panel='nownext'><h2>What the machine is doing</h2>{block('Now', s['now'])}{block('Next', s['next'])}</section>"


REFRESH_JS = """(function(){
var live=document.getElementById('live');if(!live)return;
var every=(+live.dataset.every||60)*1000,seen=Date.now(),dirty=false,failed=false;
function el(){return document.getElementById('age');}
function fmt(s){return s<90?Math.round(s)+' s':s<5400?Math.round(s/60)+' min':(s/3600).toFixed(1)+' h';}
function tick(){var a=el();if(!a)return;var s=(+live.dataset.now-+live.dataset.gen)+(Date.now()-seen)/1000;
a.textContent=(failed?'refresh failed, showing data ':'')+fmt(Math.max(0,s))+' old';
a.className=failed||s*1000>3*every?'stale':'';}
function busy(){var f=document.activeElement;return dirty||(f&&f.closest&&f.closest('form')&&f!==document.body);}
live.addEventListener('change',function(e){if(e.target.closest&&e.target.closest('form'))dirty=true;});
function refresh(){if(busy()){var a=el();if(a)a.textContent+=' (refresh waits on your choice)';return;}
fetch(location.href,{cache:'no-store',credentials:'same-origin'}).then(function(r){if(!r.ok)throw new Error(r.status);return r.text();})
.then(function(t){var n=new DOMParser().parseFromString(t,'text/html').getElementById('live');if(!n)throw new Error('no page');
live.innerHTML=n.innerHTML;live.dataset.gen=n.dataset.gen;live.dataset.now=n.dataset.now;seen=Date.now();dirty=false;failed=false;tick();})
.catch(function(){failed=true;tick();});}
setInterval(tick,5000);setInterval(refresh,every);tick();})();"""


def _rows(key: str, r: dict, tok: str) -> str:
    """The buttons beside a tile's listed items, for a device that may press; a section that fails to read adds none. #2135."""
    from harness import status_buttons
    rows = {"queue": status_buttons.jobs, "discovery": status_buttons.discovery, "store": status_buttons.store}
    if not tok or key not in rows:
        return ""
    try:
        return rows[key](r, tok)
    except Exception as e:  # noqa: BLE001 - a broken button row must not take its tile down
        return f"<p class='nn'>buttons not drawn: {esc(type(e).__name__)}</p>"


def _acts(r: dict, tok: str):
    from harness import status_buttons
    return status_buttons.feature(r, tok) if tok else None


def _gate_acts(r: dict, tok: str):
    from harness import status_buttons
    return status_buttons.closed_lanes(r, tok) if tok else None


def _safe(name: str, fn, *args) -> str:
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001 - one broken section must not 500 the page
        return f"<section class='panel'><h2>{esc(name)}</h2><p class='head'>{_badge(UNKNOWN)} could not render: {esc(type(e).__name__)}</p></section>"


def page(r: dict, lines: dict[str, list[str]], now: float | None = None, extra: str = "", token: str = "") -> str:
    """The page: the Needs-you band, six tiles, the ratio panel, the 24 h strip, the feature table and the monitor grid."""
    from harness import status_words
    now = time.time() if now is None else now
    try:
        pn = r.get("panels") or status_words.panels(r, now)
    except Exception:  # noqa: BLE001 - a panel that cannot be worded falls back to the raw lines
        pn = {}
    tw = pn.get("tiles") or {}
    gen = r["generated"]
    every = int(r.get("refresh_s") or 60)
    out = ["<!doctype html><html><head><meta charset='utf-8'>",
           "<meta name='viewport' content='width=device-width,initial-scale=1'>",
           f"<noscript><meta http-equiv='refresh' content='{every}'></noscript>",
           f"<title>SoHoT status</title><style>{CSS}</style></head><body>",
           f"<div id='live' data-gen='{gen:.0f}' data-now='{now:.0f}' data-every='{every}'>",
           f"<div class='top'><h1>SoHoT status</h1><span class='asof'>gathered {_when(gen, now)} · data <span id='age'>"
           f"{esc(span(max(0.0, now - gen)))} old</span> · <a href='status.json'>json</a></span></div>"]
    out.append(_safe("Needs you", _band, r, now, token))
    out.append(_safe("What the machine is doing", _now_next, r, now))
    out.append("<div class='tiles'>")
    out.append(_safe("Tiles", lambda: "".join(_tile(t, (tw.get(t["name"]) or {}).get("lines") or lines.get(t["name"]) or [], r[t["key"]].get("as_of"), now,
                                                    _rows(t["key"], r, token), (tw.get(t["name"]) or {}).get("details") or ())
                                              for t in tiles(r, now))))
    out.append("</div>")
    out.append(_safe("Ratio", _ratio, r["ratio"], lines.get("Ratio") or [], now))
    out.append(_safe("Timeline", _timeline, r.get("timeline") or {"error": "not gathered"}, now))
    out.append(_safe("Discovery flow", _flow, r.get("discovery_flow") or {"error": "not gathered"}, now, r.get("needs_you") or [], pn))
    out.append(_safe("Discovery yield", _yield, r.get("pipeline_yield") or {"error": "not gathered"}, now, pn))
    out.append(_safe("Features", _features, r.get("features") or {"error": "not gathered"}, now, _acts(r, token), pn))
    out.append(_safe("Closed lanes", _closed_lanes, r.get("lane_gate") or {"error": "not gathered"}, now, _gate_acts(r, token)))
    out.append(_safe("Case supply", _case_supply, r.get("lane_gate") or {"error": "not gathered"}, now))
    out.append(_safe("Lane bottlenecks", _bottleneck, r.get("bottleneck") or {"error": "not gathered"}, now))
    out.append(_safe("Checks", _checks, r["monitor"]))
    out.append(extra)
    out.append(f"</div><script>{REFRESH_JS}</script></body></html>")
    return "\n".join(out)
