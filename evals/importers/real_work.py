"""Seeded code cases in the shapes of Claude Code subtasks (#1690 offload targets), a separate split from the synthetic holdout. #2289.

Every task is synthetic but modelled on the work: a function edit, tests for a function, a refactor given as a diff,
a log parser, a diff parser. Nothing is copied from a private repo, a log or a machine.
"""
from __future__ import annotations

import difflib
import hashlib
import random
import re
import sys

from evals.importers import Imported, provenance

LANE = "code"
VERSION = "1"
SEED = 2289
DATE = "2026-12-02"
SOURCE = f"generated:evals.importers.real_work v{VERSION} seed {SEED}"
DATASET = "SoHoT real-work-shaped code cases"
URL = "https://github.com/unxmaal/SoHoT/blob/main/evals/importers/real_work.py"
LICENSE = "generated"
REVISION = hashlib.sha1(SOURCE.encode("utf-8")).hexdigest()
_KEY = "real-work"
#: One round of 15 draws: how many cases of each shape; eight rounds make 120.
ROUND = ["edit", "tests", "refactor", "log", "diff", "edit", "tests", "refactor", "log", "diff", "edit", "tests", "refactor", "edit", "tests"]
COUNT = 120
TRANSFORM = ("a seeded synthetic task in the shape of a Claude Code subtask; checks are the reference's own results on "
             "seeded inputs; the known-wrong answer must fail at least one check")
#: The helpers a test-writing check calls, run before the answer like any import source's preamble.
PREAMBLE = '''\
def _rw_run(g, impl):
    ns = {}
    exec(impl, ns)
    names = [k for k in ns if not k.startswith("__")]
    tests = [g[k] for k in sorted(g) if k.startswith("test_") and callable(g[k])]
    if not tests:
        return False
    saved = {k: g[k] for k in names if k in g}
    g.update({k: ns[k] for k in names})
    try:
        for t in tests:
            t()
        return True
    except Exception:
        return False
    finally:
        for k in names:
            g.pop(k, None)
        g.update(saved)


def _rw_kills(g, good, bad):
    return _rw_run(g, good) and not _rw_run(g, bad)
'''


def _exec(src: str, ns: dict) -> None:
    exec(compile(src, "<case>", "exec", dont_inherit=True), ns)  # noqa: S102 - the generator's own code, never model output


def _eval(src: str, ns: dict):
    return eval(compile(src, "<check>", "eval", dont_inherit=True), ns)  # noqa: S307


def _fill(src: str, **kw) -> str:
    for k, v in kw.items():
        src = src.replace(f"@{k}@", str(v))
    return src


def _raises(_fn, *_args, exc=Exception, **_kwargs):
    try:
        _fn(*_args, **_kwargs)
    except exc:
        return True
    return False


def _grade(source: str, checks: list[str]) -> bool:
    """The code lane's verdict without a subprocess: the preamble, the source, then every check expression."""
    ns = {"raises": _raises}
    try:
        _exec(PREAMBLE, ns)
        _exec(source, ns)
    except Exception:
        return False
    for c in checks:
        try:
            if not _eval(c, ns):
                return False
        except Exception:
            return False
    return True


def _expect(ns: dict, fn: str, args: str) -> str:
    """The check for `fn(args)`: equal to what the reference returns, or raising what it raises."""
    try:
        got = _eval(f"{fn}({args})", ns)
    except Exception as e:
        return f"raises(lambda: {fn}({args}), exc={type(e).__name__})"
    return f"{fn}({args}) == {got!r}"


def _checks(ref: str, fn: str, pool: list[str]) -> list[str]:
    ns: dict = {}
    _exec(ref, ns)
    out = []
    for args in pool:
        c = _expect(ns, fn, args)
        if c not in out:
            out.append(c)
    return out


def _wordlist(r, n: int) -> list[str]:
    words = ["alpha", "beta", "gamma", "delta", "omega", "sigma", "theta", "kappa"]
    return [w if r.random() < 0.75 else w.upper() for w in (r.choice(words) for _ in range(n))]


def _edit_prompt(orig: str, instr: str) -> str:
    return (f"Here is a function from a project:\n\n```python\n{orig}```\n\n{instr}\n\n"
            "Return the complete updated function and nothing else.")


# --- shape: a single-function edit ------------------------------------------------------------

def _e_limit(r):
    fn = r.choice(["top_lines", "common_lines", "line_counts", "repeated_lines", "tally_lines"])
    a = r.choice(["lines", "entries", "rows"])
    orig = _fill('''def @fn@(@a@):
    seen = {}
    for line in @a@:
        key = line.strip().lower()
        if key:
            seen[key] = seen.get(key, 0) + 1
    return sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))
''', fn=fn, a=a)
    ref = _fill('''def @fn@(@a@, limit=None):
    seen = {}
    for line in @a@:
        key = line.strip().lower()
        if key:
            seen[key] = seen.get(key, 0) + 1
    ranked = sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))
    return ranked if limit is None else ranked[:limit]
''', fn=fn, a=a)
    wrong = ref.replace(f"for line in {a}:", f"for line in {a}[:limit]:")
    pool = [f"{_wordlist(r, 9)!r}", f"{_wordlist(r, 8)!r}, limit=2", f"{_wordlist(r, 10)!r}, limit=1",
            f"{_wordlist(r, 6)!r}, limit=0", f"{_wordlist(r, 12)!r}, limit=3", "[]", "[' ', '']"]
    return {"fn": fn, "prompt": _edit_prompt(orig, "Add an optional keyword parameter `limit` (default None). When it is "
            "an integer, return only that many of the highest-ranked entries; counting and ordering are unchanged."),
            "ref": ref, "wrong": wrong, "pool": pool}


def _e_kv(r):
    fn = r.choice(["parse_settings", "read_pairs", "parse_kv", "load_env_text", "parse_config_text"])
    c = r.choice("#;")
    orig = _fill('''def @fn@(text):
    out = {}
    for line in text.splitlines():
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip()
    return out
''', fn=fn)
    ref = _fill('''def @fn@(text):
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("@c@") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip()
    return out
''', fn=fn, c=c)
    wrong = ref.replace(' or "=" not in line', "")
    texts = [f"mode = fast\n{c} note\n\nlevel=3", f"a=1\nstray line\nb = x=y", f"  {c} indented comment\nk = v\n  \n",
             "", "only\nlines\nhere", f"host_name=primary\n{c}=not a key\nport=80"]
    return {"fn": fn, "prompt": _edit_prompt(orig, f"Ignore blank lines, lines whose first non-space character is `{c}`, "
            "and lines with no `=`. A value may itself contain `=`; only the first one splits."),
            "ref": ref, "wrong": wrong, "pool": [repr(t) for t in texts]}


def _e_chunk(r):
    fn = r.choice(["batches", "split_into_chunks", "chunk", "in_groups", "paginate_items"])
    s, n = r.choice([("items", "size"), ("seq", "n"), ("values", "per")])
    orig = _fill('''def @fn@(@s@, @n@):
    out = []
    for i in range(0, len(@s@) - @n@, @n@):
        out.append(@s@[i:i + @n@])
    return out
''', fn=fn, s=s, n=n)
    ref = _fill('''def @fn@(@s@, @n@):
    if @n@ < 1:
        raise ValueError("chunk size must be at least 1")
    out = []
    for i in range(0, len(@s@), @n@):
        out.append(@s@[i:i + @n@])
    return out
''', fn=fn, s=s, n=n)
    wrong = ref.replace(f"    if {n} < 1:\n        raise ValueError(\"chunk size must be at least 1\")\n", "")
    pool = [f"{list(range(7))}, 3", f"{list(range(6))}, 3", f"{list(range(1))}, 4", "[], 2", f"{list(range(5))}, 1",
            f"{list(range(5))}, -2", f"{list(range(4))}, 0", f"{list('abcdefgh')}, 5"]
    return {"fn": fn, "prompt": _edit_prompt(orig, f"It drops the final chunk. Fix it so every item is included "
            f"(the last chunk may be shorter), and raise ValueError when `{n}` is less than 1."),
            "ref": ref, "wrong": wrong, "pool": pool}


def _e_sort(r):
    fn = r.choice(["rank_rows", "leaderboard", "order_entries", "sort_scores", "rank_players"])
    f = r.choice(["score", "points", "rating"])
    orig = _fill('''def @fn@(rows):
    return sorted(rows, key=lambda row: row["@f@"], reverse=True)
''', fn=fn, f=f)
    ref = _fill('''def @fn@(rows):
    scored = [row for row in rows if row["@f@"] is not None]
    unscored = [row for row in rows if row["@f@"] is None]
    scored.sort(key=lambda row: (-row["@f@"], row["name"]))
    unscored.sort(key=lambda row: row["name"])
    return scored + unscored
''', fn=fn, f=f)
    wrong = _fill('def @fn@(rows):\n    return sorted(rows, key=lambda row: (-(row["@f@"] or 0), row["name"]))\n', fn=fn, f=f)
    names = ["ann", "bo", "cy", "di", "ed", "flo", "gus"]

    def rows(n):
        picks = r.sample(names, n)
        return [{"name": p, f: r.choice([None, -2, 0, 3, 3, 5, 7])} for p in picks]
    pool = [repr(rows(5)), repr(rows(6)), repr(rows(4)), repr([{"name": "zed", f: None}, {"name": "amy", f: 0}, {"name": "kim", f: -1}]), "[]"]
    return {"fn": fn, "prompt": _edit_prompt(orig, f"Order by `{f}` from high to low and break ties by `name` ascending. "
            f"Rows whose `{f}` is None go last, also ordered by `name`."),
            "ref": ref, "wrong": wrong, "pool": pool}


def _e_mean(r):
    fn = r.choice(["average", "mean_value", "avg_reading", "mean_of", "typical"])
    a = r.choice(["values", "readings", "samples"])
    orig = _fill("def @fn@(@a@):\n    return sum(@a@) / len(@a@)\n", fn=fn, a=a)
    ref = _fill('''def @fn@(@a@):
    nums = [x for x in @a@ if x is not None]
    if not nums:
        return None
    return round(sum(nums) / len(nums), 2)
''', fn=fn, a=a)
    wrong = ref.replace("sum(nums) / len(nums)", f"sum(nums) / len({a})")
    pool = ["[1, 2, 4]", "[1, None, 2]", "[None, None]", "[]", "[5]", "[2, 3, None, 3, 1]", "[1.5, 2.25, None]", "[7, 8, 8, 8]"]
    return {"fn": fn, "prompt": _edit_prompt(orig, "Ignore None entries and return None when no numbers are left (an empty "
            "list included). Round the result to 2 decimals."), "ref": ref, "wrong": wrong, "pool": pool}


def _e_pct(r):
    fn = r.choice(["percent", "pct_of", "share_pct", "ratio_pct", "as_percent"])
    a, b = r.choice([("part", "whole"), ("done", "total"), ("hits", "calls")])
    orig = _fill("def @fn@(@a@, @b@):\n    return round(100 * @a@ / @b@, 1)\n", fn=fn, a=a, b=b)
    ref = _fill('''def @fn@(@a@, @b@):
    if @b@ <= 0 or @a@ < 0:
        raise ValueError("@b@ must be positive and @a@ must not be negative")
    return round(100 * @a@ / @b@, 1)
''', fn=fn, a=a, b=b)
    wrong = ref.replace(f"if {b} <= 0 or", f"if {b} < 0 or")
    pool = ["1, 4", "3, 7", "0, 5", "9, 3", "5, 0", "2, -4", "-1, 4", "7, 7"]
    return {"fn": fn, "prompt": _edit_prompt(orig, f"Raise ValueError when `{b}` is not positive or `{a}` is negative. "
            f"A `{a}` above `{b}` is allowed. Otherwise behave as before."), "ref": ref, "wrong": wrong, "pool": pool}


def _e_render(r):
    fn = r.choice(["render_rows", "format_pairs", "show_fields", "render_report", "format_table"])
    orig = _fill('''def @fn@(rows):
    return "\\n".join(f"{name}: {value}" for name, value in rows)
''', fn=fn)
    ref = _fill('''def @fn@(rows, sep=": ", title=None):
    lines = [f"{name}{sep}{value}" for name, value in rows]
    if title is not None:
        lines = [title, "-" * len(title)] + lines
    return "\\n".join(lines)
''', fn=fn)
    wrong = ref.replace('"-" * len(title)', '"---"')
    pool = ["[('a', 1), ('bb', 2)]", "[('a', 1)], sep=' = '", "[('x', 'y')], title='Report'", "[('k', 1), ('m', 2)], sep='=', title='Settings 2'",
            "[], title='Empty'", "[]", "[('n', 0)], title='T'"]
    return {"fn": fn, "prompt": _edit_prompt(orig, "Add keyword parameters `sep` (default `': '`) used between name and value, "
            "and `title` (default None). When a title is given, start the output with the title line and then a line of "
            "`-` as long as the title."), "ref": ref, "wrong": wrong, "pool": pool}


def _e_page(r):
    fn = r.choice(["page_bounds", "page_slice", "window_for_page", "page_range", "slice_for_page"])
    orig = _fill("def @fn@(page, size, total):\n    start = page * size\n    return start, start + size\n", fn=fn)
    ref = _fill('''def @fn@(page, size, total):
    if page < 1 or size < 1:
        raise ValueError("page and size must be at least 1")
    start = (page - 1) * size
    if start > total or (start == total and page > 1):
        raise ValueError("page is past the end")
    return start, min(start + size, total)
''', fn=fn)
    wrong = ref.replace("min(start + size, total)", "start + size")
    pool = ["1, 20, 45", "2, 20, 45", "3, 20, 45", "4, 20, 45", "1, 10, 0", "2, 10, 10", "0, 10, 30", "2, 0, 30", "3, 10, 25"]
    return {"fn": fn, "prompt": _edit_prompt(orig, "Pages are numbered from 1. Clamp the end to `total`. Raise ValueError when "
            "`page` or `size` is below 1 or the page starts past the end of the data (page 1 of an empty `total` is fine and "
            "returns `(0, 0)`)."), "ref": ref, "wrong": wrong, "pool": pool}


EDITS = [_e_limit, _e_kv, _e_chunk, _e_sort, _e_mean, _e_pct, _e_render, _e_page]


def _edit(r, k):
    p = EDITS[k % len(EDITS)](r)
    return {**p, "checks": _checks(p["ref"], p["fn"], p["pool"]), "template": EDITS[k % len(EDITS)].__name__[3:]}


# --- shape: tests for a function ---------------------------------------------------------------

def _t_clamp(r):
    fn = r.choice(["clamp", "limit_to_range", "bound", "clip_value", "restrict"])
    lo = r.randint(-5, 3)
    hi = lo + r.randint(4, 9)
    src = _fill('''def @fn@(value, low, high):
    if low > high:
        raise ValueError("low must not exceed high")
    if value < low:
        return low
    if value > high:
        return high
    return value
''', fn=fn)
    pool = [f"{lo + 2}, {lo}, {hi}", f"{lo - 3}, {lo}, {hi}", f"{hi + 4}, {lo}, {hi}", f"{lo}, {lo}, {hi}", f"{hi}, {lo}, {hi}",
            f"{lo}, {lo}, {lo}", f"{hi}, {hi}, {lo}"]
    muts = [("if low > high", "if low >= high"), ("return low", "return high"), ("if value > high", "if value >= high"),
            ('raise ValueError("low must not exceed high")', "return value"), ("return high", "return low")]
    return fn, src, pool, muts


def _t_duration(r):
    fn = r.choice(["parse_duration", "to_seconds", "duration_seconds", "read_span", "span_to_s"])
    units = r.choice([{"d": 86400, "h": 3600, "m": 60, "s": 1}, {"h": 3600, "m": 60, "s": 1}, {"w": 604800, "d": 86400, "h": 3600}])
    keys = "".join(units)
    src = _fill('''import re


def @fn@(text):
    if not re.fullmatch(r"(\\d+[@k@])+", text):
        raise ValueError("bad duration")
    total = 0
    for amount, unit in re.findall(r"(\\d+)([@k@])", text):
        total += int(amount) * @u@[unit]
    return total
''', fn=fn, k=keys, u=repr(units))
    first, second = list(units)[0], list(units)[1]
    pool = [f"'2{first}'", f"'1{first}30{second}'", f"'45{second}'", f"'{keys[-1]}'", "''", "'abc'", f"'10{second}5'", f"'1x'", f"'12{second}3{keys[-1]}'"]
    muts = [(f"'{k}': {v}", f"'{k}': {v // 2 + 1}") for k, v in units.items() if v > 1]
    muts += [("re.fullmatch", "re.match"), ("total +=", "total ="), ("int(amount)", "1")]
    return fn, src, pool, muts


def _t_dedupe(r):
    fn = r.choice(["dedupe", "unique_by", "drop_repeats", "first_of_each", "distinct"])
    src = _fill('''def @fn@(items, key=None):
    seen = set()
    out = []
    for item in items:
        k = item if key is None else key(item)
        if k in seen:
            continue
        seen.add(k)
        out.append(item)
    return out
''', fn=fn)
    pool = ["['b', 'a', 'b']", "[]", "[3, 1, 3, 2, 1]", "['a', 'B', 'b', 'A'], key=str.lower", "[(1, 'x'), (2, 'x'), (3, 'y')], key=lambda t: t[1]",
            "[5, 5, 5]", "['Ab', 'aB', 'cd'], key=len"]
    muts = [("continue", "break"), ("out.append(item)", "out.append(k)"), ("k = item if key is None else key(item)", "k = item"),
            ("seen.add(k)", "pass")]
    return fn, src, pool, muts


def _t_chunks(r):
    fn = r.choice(["chunks", "group_by_size", "take_in_groups", "batched", "slices_of"])
    src = _fill('''def @fn@(items, size):
    if size < 1:
        raise ValueError("size must be positive")
    return [list(items[i:i + size]) for i in range(0, len(items), size)]
''', fn=fn)
    pool = ["[1, 2, 3, 4, 5], 2", "[1, 2, 3, 4], 2", "[], 3", "[1, 2], 5", "(1, 2, 3), 2", "[1, 2, 3], 1", "[1, 2, 3], 0", "[1, 2, 3, 4, 5, 6, 7], 3"]
    muts = [("size < 1", "size < 0"), ("range(0, len(items), size)", "range(0, len(items) - 1, size)"), ("i + size", "i + size - 1"),
            ("list(items[i:i + size])", "items[i:i + size]"), ('raise ValueError("size must be positive")', "return []")]
    return fn, src, pool, muts


def _t_bytes(r):
    fn = r.choice(["format_bytes", "human_size", "size_label", "pretty_bytes", "byte_label"])
    base = r.choice([1000, 1024])
    src = _fill('''def @fn@(n):
    if n < 0:
        raise ValueError("negative size")
    size = float(n)
    for unit in ["B", "KB", "MB", "GB"]:
        if size < @b@:
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= @b@
    return f"{size:.1f} TB"
''', fn=fn, b=base)
    pool = ["0", "999", f"{base}", f"{base - 1}", f"{base * base}", f"{base * base * 3 + base * 100}", f"{base ** 3 * 2}", f"{base ** 4 * 5}", "-1"]
    other = 1000 if base == 1024 else 1024
    muts = [(f"size < {base}", f"size <= {base}"), (f"size /= {base}", f"size /= {other}"), (":.1f} {unit}", ":.0f} {unit}"), (f"size < {base}", f"size < {base + 1}"),
            ("return f\"{int(size)} B\"", "return f\"{size:.1f} B\"")]
    return fn, src, pool, muts


def _t_moving(r):
    fn = r.choice(["moving_average", "rolling_mean", "window_means", "smooth", "sliding_avg"])
    src = _fill('''def @fn@(values, window):
    if window < 1:
        raise ValueError("window must be at least 1")
    out = []
    for i in range(len(values) - window + 1):
        out.append(round(sum(values[i:i + window]) / window, 2))
    return out
''', fn=fn)
    pool = ["[1, 2, 3, 4], 2", "[1, 2, 3, 4], 4", "[1, 2, 3], 5", "[], 2", "[1, 2, 4, 8, 16], 3", "[1, 2], 0", "[5], 1", "[1, 2, 2], 2"]
    muts = [("len(values) - window + 1", "len(values) - window"), ("/ window, 2", "// window, 2"), ("window < 1", "window < 0"),
            ("i + window", "i + window - 1"), ("round(", "int(")]
    return fn, src, pool, muts


def _t_semver(r):
    fn = r.choice(["is_semver", "valid_version", "looks_like_semver", "check_version", "is_dotted_triple"])
    src = _fill('''def @fn@(text):
    parts = text.split(".")
    if len(parts) != 3:
        return False
    for part in parts:
        if not part.isdigit():
            return False
        if len(part) > 1 and part.startswith("0"):
            return False
    return True
''', fn=fn)
    pool = ["'1.2.3'", "'1.2'", "'1.2.3.4'", "'1.02.3'", "'a.b.c'", "'1..3'", "''", "'0.0.0'", "'7.20.30'", "'1.2.x'"]
    muts = [("!= 3", "< 3"), ("part.isdigit()", "part.isalnum()"), ("len(part) > 1 and ", ""), ("return True", "return len(text) > 4"),
            ("!= 3", "> 3")]
    return fn, src, pool, muts


def _t_words(r):
    fn = r.choice(["top_words", "word_ranking", "most_common", "frequent_words", "rank_words"])
    src = _fill('''def @fn@(text, n):
    counts = {}
    for word in text.lower().split():
        word = word.strip(".,;:!?")
        if word:
            counts[word] = counts.get(word, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return ranked[:n]
''', fn=fn)
    pool = ["'the cat and the hat', 2", "'A a a b B c', 5", "'go, go; stop!', 1", "'', 3", "'x y z', 0", "'tie b a c', 3", "'... ,,,', 2", "'one two two three three three', 2"]
    muts = [("text.lower().split()", "text.split()"), ("(-kv[1], kv[0])", "(kv[1], kv[0])"), ("ranked[:n]", "ranked[:n + 1]"),
            (".strip(\".,;:!?\")", ""), ("(-kv[1], kv[0])", "(-kv[1],)")]
    return fn, src, pool, muts


TESTERS = [_t_clamp, _t_duration, _t_dedupe, _t_chunks, _t_bytes, _t_moving, _t_semver, _t_words]


def _body(fn: str, args: str, ns: dict, k: int) -> str:
    try:
        got = _eval(f"{fn}({args})", ns)
    except Exception as e:
        name = type(e).__name__
        return (f"def test_{fn}_{k}():\n    caught = False\n    try:\n        {fn}({args})\n    except {name}:\n"
                f"        caught = True\n    assert caught, \"expected {name}\"\n")
    return f"def test_{fn}_{k}():\n    assert {fn}({args}) == {got!r}\n"


def _survivors(tests: str, good: str, muts: list[str]) -> list[bool]:
    """For each mutant, whether `tests` still passes against it."""
    g: dict = {}
    _exec(PREAMBLE, g)
    _exec(tests, g)
    return [g["_rw_run"](g, m) for m in muts]


def _tests(r, k):
    tester = TESTERS[k % len(TESTERS)]
    fn, src, pool, muts = tester(r)
    ns: dict = {}
    _exec(src, ns)
    mutants = []
    for old, new in muts:
        m = src.replace(old, new, 1)
        if m != src and m not in mutants:
            compile(m, "<mutant>", "exec")
            mutants.append(m)
    full = "\n".join(_body(fn, a, ns, i) for i, a in enumerate(pool, 1))
    alive = _survivors(full, src, mutants)
    killable = [m for m, a in zip(mutants, alive) if not a]
    if len(killable) < 3:
        return None
    weak = "\n".join(_body(fn, a, ns, i) for i, a in enumerate(pool[:2], 1))
    if not any(_survivors(weak, src, killable)):
        return None
    shown = (f"A function from our codebase has no tests.\n\n```python\n{src}```\n\nWrite tests for it: functions named "
             "`test_*` that use plain `assert` statements and need no imports or fixtures. They will be run against this "
             "implementation, which they must pass, and against variants with one bug each, where at least one test must fail. "
             "Return only the code.")
    checks = [f"_rw_run(globals(), {src!r})"] + [f"_rw_kills(globals(), {src!r}, {m!r})" for m in killable]
    return {"fn": fn, "prompt": shown, "ref": full, "wrong": weak, "checks": checks, "template": tester.__name__[3:]}


# --- shape: a refactor given as a diff ------------------------------------------------------------

def _diff(orig: str, new: str) -> str:
    return "".join(difflib.unified_diff(orig.splitlines(True), new.splitlines(True), "a/module.py", "b/module.py"))


def _r_helper(r):
    fn = r.choice(["clean_names", "collect_names", "name_set", "usernames", "tidy_names"])
    h = r.choice(["_norm_name", "_clean", "_key_of", "_canonical"])
    f = r.choice(["name", "label", "title"])
    orig = _fill('''def @fn@(rows):
    out = []
    for row in rows:
        value = row.get("@f@", "").strip().lower()
        if value:
            out.append(value)
    return sorted(set(out))
''', fn=fn, f=f)
    ref = _fill('''def @h@(row):
    return row.get("@f@", "").strip().lower()


def @fn@(rows):
    out = []
    for row in rows:
        value = @h@(row)
        if value:
            out.append(value)
    return sorted(set(out))
''', fn=fn, h=h, f=f)
    wrong = ref.replace(".strip().lower()", ".strip()")
    pool = [f"[{{'{f}': ' Ann '}}, {{'{f}': 'ann'}}, {{'{f}': ''}}]", "[]", f"[{{'{f}': 'Zed'}}, {{}}, {{'{f}': 'amy '}}]", f"[{{'{f}': '  '}}]"]
    struct = [f"callable(globals().get({h!r}))", f"{h!r} in {fn}.__code__.co_names"]
    return {"fn": fn, "orig": orig, "ref": ref, "wrong": wrong, "pool": pool, "struct": struct,
            "instr": f"Extract the per-row cleanup into a helper named `{h}`."}


def _r_const(r):
    fn = r.choice(["is_stale", "has_expired", "too_old", "past_ttl", "needs_refresh"])
    c = r.choice(["MAX_AGE_S", "TTL_SECONDS", "STALE_AFTER_S", "CACHE_TTL_S"])
    n = r.choice([86400, 3600 * 6, 604800, 7200, 172800])
    orig = _fill("def @fn@(age_s, grace_s=0):\n    return age_s > @n@ + grace_s\n", fn=fn, n=n)
    ref = _fill("@c@ = @n@\n\n\ndef @fn@(age_s, grace_s=0):\n    return age_s > @c@ + grace_s\n", fn=fn, c=c, n=n)
    wrong = ref.replace(f"{c} = {n}", f"{c} = {n - 60}")
    pool = [f"{n}", f"{n + 1}", f"{n - 5}", f"{n}, 30", f"{n + 20}, grace_s=30", "0"]
    struct = [f"globals().get({c!r}) == {n}", f"{n} not in {fn}.__code__.co_consts"]
    return {"fn": fn, "orig": orig, "ref": ref, "wrong": wrong, "pool": pool, "struct": struct,
            "instr": f"Move the literal {n} into a module constant named `{c}`."}


def _r_kwonly(r):
    fn = r.choice(["join_path", "label_parts", "build_key", "make_label", "assemble"])
    orig = _fill('''def @fn@(parts, sep, upper, limit):
    items = [p for p in parts if p]
    if limit is not None:
        items = items[:limit]
    text = sep.join(items)
    return text.upper() if upper else text
''', fn=fn)
    ref = _fill('''def @fn@(parts, *, sep, upper, limit):
    items = [p for p in parts if p]
    if limit is not None:
        items = items[:limit]
    text = sep.join(items)
    return text.upper() if upper else text
''', fn=fn)
    wrong = ref.replace("*, sep, upper, limit", "sep, *, upper, limit")
    pool = ["['a', '', 'b'], sep='-', upper=False, limit=None", "['a', 'b', 'c'], sep='/', upper=True, limit=2", "[], sep=',', upper=False, limit=1",
            "['x'], sep='.', upper=True, limit=0", "['p', 'q'], sep='', upper=False, limit=5"]
    struct = [f"{fn}.__code__.co_argcount == 1", f"{fn}.__code__.co_kwonlyargcount == 3"]
    return {"fn": fn, "orig": orig, "ref": ref, "wrong": wrong, "pool": pool, "struct": struct,
            "instr": "Make `sep`, `upper` and `limit` keyword-only; `parts` stays positional."}


def _r_table(r):
    fn = r.choice(["apply_op", "run_op", "evaluate", "calc", "combine"])
    t = r.choice(["OPS", "OPERATORS", "HANDLERS"])
    orig = _fill('''def @fn@(op, a, b):
    if op == "add":
        return a + b
    elif op == "sub":
        return a - b
    elif op == "mul":
        return a * b
    elif op == "max":
        return max(a, b)
    raise ValueError(f"unknown op {op}")
''', fn=fn)
    ref = _fill('''@t@ = {
    "add": lambda a, b: a + b,
    "sub": lambda a, b: a - b,
    "mul": lambda a, b: a * b,
    "max": max,
}


def @fn@(op, a, b):
    if op not in @t@:
        raise ValueError(f"unknown op {op}")
    return @t@[op](a, b)
''', fn=fn, t=t)
    wrong = ref.replace('    "max": max,\n', "")
    pool = ["'add', 2, 3", "'sub', 2, 3", "'mul', 4, 5", "'max', 4, 9", "'max', 9, 4", "'div', 1, 2", "'', 1, 1"]
    struct = [f"isinstance(globals().get({t!r}), dict)", f"set(globals().get({t!r}, {{}})) == {{'add', 'sub', 'mul', 'max'}}"]
    return {"fn": fn, "orig": orig, "ref": ref, "wrong": wrong, "pool": pool, "struct": struct,
            "instr": f"Replace the if/elif chain with a module-level dict named `{t}` keyed by operation name."}


def _r_hints(r):
    fn = r.choice(["split_pair", "count_hits", "join_ids", "pick_first", "scale_all"])
    kind = r.choice(["pair", "count", "join", "first"])
    srcs = {
        "pair": ("def @fn@(text, sep):\n    left, _, right = text.partition(sep)\n    return left, right\n",
                 "def @fn@(text: str, sep: str) -> tuple[str, str]:\n    left, _, right = text.partition(sep)\n    return left, right\n",
                 "{'text': str, 'sep': str, 'return': tuple[str, str]}", ["'a=b', '='", "'ab', '='", "'', ','", "'x,y,z', ','"],
                 "def @fn@(text: str, sep: str) -> str:\n    left, _, right = text.partition(sep)\n    return left, right\n"),
        "count": ("def @fn@(values, target):\n    return sum(1 for v in values if v == target)\n",
                  "def @fn@(values: list[int], target: int) -> int:\n    return sum(1 for v in values if v == target)\n",
                  "{'values': list[int], 'target': int, 'return': int}", ["[1, 2, 1], 1", "[], 3", "[4, 4, 4], 4", "[1, 2], 9"],
                  "def @fn@(values: list[int], target: int) -> bool:\n    return sum(1 for v in values if v == target)\n"),
        "join": ("def @fn@(ids, sep=','):\n    return sep.join(str(i) for i in ids)\n",
                 "def @fn@(ids: list[int], sep: str = ',') -> str:\n    return sep.join(str(i) for i in ids)\n",
                 "{'ids': list[int], 'sep': str, 'return': str}", ["[1, 2, 3]", "[7], sep='-'", "[]", "[10, 20], ' '"],
                 "def @fn@(ids: list[int], sep: str = ',') -> list[str]:\n    return sep.join(str(i) for i in ids)\n"),
        "first": ("def @fn@(items, default=None):\n    return items[0] if items else default\n",
                  "def @fn@(items: list[str], default: str | None = None) -> str | None:\n    return items[0] if items else default\n",
                  "{'items': list[str], 'default': str | None, 'return': str | None}", ["['a', 'b']", "[]", "[], 'z'", "['q'], 'z'"],
                  "def @fn@(items: list[str], default: str = None) -> str | None:\n    return items[0] if items else default\n"),
    }
    o, n, ann, pool, w = srcs[kind]
    orig, ref, wrong = _fill(o, fn=fn), _fill(n, fn=fn), _fill(w, fn=fn)
    struct = [f"{fn}.__annotations__ == {ann}"]
    return {"fn": fn, "orig": orig, "ref": ref, "wrong": wrong, "pool": pool, "struct": struct,
            "instr": "Add type hints to the signature, with no other change."}


def _r_inline(r):
    fn = r.choice(["order_total", "basket_cents", "cart_total", "invoice_cents", "bill_cents"])
    h = r.choice(["_with_tax", "_apply_rate", "_plus_vat"])
    k = r.choice([8, 10, 20, 25])
    orig = _fill('''def @h@(amount):
    return amount + amount * @k@ // 100


def @fn@(prices):
    return sum(@h@(p) for p in prices if p > 0)
''', fn=fn, h=h, k=k)
    ref = _fill("def @fn@(prices):\n    return sum(p + p * @k@ // 100 for p in prices if p > 0)\n", fn=fn, k=k)
    wrong = ref.replace(f"p * {k} // 100", f"p * {k} / 100")
    pool = ["[100, 250, -5, 0]", "[]", "[7, 9, 11]", "[1000]", "[3, -3, 33]"]
    struct = [f"{h!r} not in globals()", f"{h!r} not in {fn}.__code__.co_names"]
    return {"fn": fn, "orig": orig, "ref": ref, "wrong": wrong, "pool": pool, "struct": struct,
            "instr": f"Inline the helper `{h}` into its one caller and delete it."}


REFACTORS = [_r_helper, _r_const, _r_kwonly, _r_table, _r_hints, _r_inline]


def _refactor(r, k):
    t = REFACTORS[k % len(REFACTORS)]
    p = t(r)
    checks = _checks(p["orig"], p["fn"], p["pool"]) + p["struct"]
    prompt = (f"Apply this refactor to the module below and return the complete resulting code (every function in it). "
              f"{p['instr']} Behaviour must not change.\n\nCurrent code:\n\n```python\n{p['orig']}```\n\n"
              f"Diff to apply:\n\n```diff\n{_diff(p['orig'], p['ref'])}```")
    return {"fn": p["fn"], "prompt": prompt, "ref": p["ref"], "wrong": p["wrong"], "lazy": p["orig"], "checks": checks,
            "template": t.__name__[3:]}


# --- shape: a log summary, as the parser a model writes for it ------------------------------------------

def _stamp(r, i):
    return f"2026-03-{r.randint(1, 28):02d}T{r.randint(0, 23):02d}:{r.randint(0, 59):02d}:{(i * 7) % 60:02d}Z"


def _l_pytest(r):
    fn = r.choice(["summarize_run", "summarize_tests", "test_report", "read_test_log"])
    mods = ["parser", "cache", "queue", "config", "report", "store"]

    def make(n):
        lines, passed, failed, error, skipped = [], 0, [], [], 0
        for i in range(n):
            tid = f"tests/test_{r.choice(mods)}.py::test_{r.choice(['load', 'save', 'merge', 'retry', 'parse', 'flush'])}_{i}"
            res = r.choice(["PASSED", "PASSED", "PASSED", "FAILED", "SKIPPED", "ERROR"])
            lines.append(f"{tid} {res}")
            if res == "PASSED":
                passed += 1
            elif res == "FAILED":
                failed.append(tid)
            elif res == "ERROR":
                error.append(tid)
            else:
                skipped += 1
        lines.insert(r.randint(0, len(lines)), "collected %d items" % n)
        lines.append(f"==== {len(failed)} failed, {passed} passed in {r.randint(1, 90)}.{r.randint(0, 9)}s ====")
        return "\n".join(lines) + "\n", {"passed": passed, "failed": sorted(failed), "error": sorted(error), "skipped": skipped}
    ref = _fill('''def @fn@(text):
    out = {"passed": 0, "failed": [], "error": [], "skipped": 0}
    for line in text.splitlines():
        parts = line.rsplit(" ", 1)
        if len(parts) != 2 or "::" not in parts[0]:
            continue
        test, result = parts
        if result == "PASSED":
            out["passed"] += 1
        elif result == "SKIPPED":
            out["skipped"] += 1
        elif result == "FAILED":
            out["failed"].append(test)
        elif result == "ERROR":
            out["error"].append(test)
    out["failed"].sort()
    out["error"].sort()
    return out
''', fn=fn)
    desc = ("a test run: one line per test, `<test id> <RESULT>` where RESULT is PASSED, FAILED, SKIPPED or ERROR (test ids contain `::`); "
            "other lines are noise. Return `{\"passed\": n, \"failed\": [ids sorted], \"error\": [ids sorted], \"skipped\": n}`.")
    wrong = ref.replace('out["failed"].sort()\n    ', "")
    return fn, desc, make, ref, wrong


def _l_levels(r):
    fn = r.choice(["summarize_log", "level_summary", "read_app_log", "log_overview"])
    msgs = ["job finished", "cache miss", "retrying upload", "connection reset", "disk almost full", "queue drained", "config reloaded"]

    def make(n):
        lines, counts, first = [], {}, None
        for i in range(n):
            lvl = r.choice(["INFO", "INFO", "INFO", "WARN", "ERROR", "DEBUG"])
            msg = r.choice(msgs)
            lines.append(f"{_stamp(r, i)} {lvl} [worker {r.randint(1, 4)}] {msg}")
            counts[lvl] = counts.get(lvl, 0) + 1
            if lvl == "ERROR" and first is None:
                first = msg
        return "\n".join(lines) + ("\n" if lines else ""), {"levels": counts, "first_error": first}
    ref = _fill('''def @fn@(text):
    levels = {}
    first = None
    for line in text.splitlines():
        parts = line.split(" ", 3)
        if len(parts) < 4:
            continue
        level = parts[1]
        levels[level] = levels.get(level, 0) + 1
        if level == "ERROR" and first is None:
            first = parts[3].split("] ", 1)[1]
    return {"levels": levels, "first_error": first}
''', fn=fn)
    desc = ("an app log: `<timestamp> <LEVEL> [worker <n>] <message>`. Return `{\"levels\": {LEVEL: count} (only levels that occur), "
            "\"first_error\": the message of the first ERROR line without the `[worker n]` part, or None}`.")
    wrong = ref.replace('first = parts[3].split("] ", 1)[1]', "first = parts[3]")
    return fn, desc, make, ref, wrong


def _l_compiler(r):
    fn = r.choice(["count_diagnostics", "summarize_build", "diag_counts", "build_summary"])
    files = ["src/parser.c", "src/lexer.c", "src/main.c", "lib/util.c", "lib/table.c"]
    kinds = ["unused variable 'i'", "implicit declaration of 'init'", "comparison of integers of different signs", "expected ';' before '}' token"]

    def make(n):
        lines, got = [], {}
        for _ in range(n):
            f, kind = r.choice(files), r.choice(["warning", "warning", "error"])
            lines.append(f"{f}:{r.randint(1, 400)}:{r.randint(1, 60)}: {kind}: {r.choice(kinds)}")
            if r.random() < 0.3:
                lines.append("    int i = 0;")
            got.setdefault(f, [0, 0])[0 if kind == "warning" else 1] += 1
        lines.insert(0, "make: entering directory 'build'")
        return "\n".join(lines) + "\n", got
    ref = _fill('''def @fn@(text):
    out = {}
    for line in text.splitlines():
        parts = line.split(":", 4)
        if len(parts) < 5 or parts[3].strip() not in ("warning", "error"):
            continue
        counts = out.setdefault(parts[0], [0, 0])
        counts[0 if parts[3].strip() == "warning" else 1] += 1
    return out
''', fn=fn)
    desc = ("compiler output: diagnostics are `<file>:<line>:<col>: warning: <text>` or `... error: <text>`; other lines are noise. "
            "Return `{file: [warnings, errors]}` for each file with at least one diagnostic.")
    wrong = ref.replace("counts[0 if parts[3].strip() == \"warning\" else 1] += 1", "counts[0] += 1")
    return fn, desc, make, ref, wrong


def _l_access(r):
    fn = r.choice(["summarize_access", "access_overview", "request_stats", "read_access_log"])
    paths = ["/api/items", "/api/items/7", "/health", "/login", "/static/app.js"]

    def make(n):
        lines, total, classes, slow = [], 0, {}, None
        for i in range(n):
            status = r.choice([200, 200, 200, 204, 301, 404, 500, 503])
            secs = round(r.uniform(0.1, 1.5), 1)
            path = r.choice(paths)
            lines.append(f'192.0.2.{r.randint(1, 60)} - - [{_stamp(r, i)}] "{r.choice(["GET", "GET", "POST"])} {path}" {status} {r.randint(10, 9000)} {secs}')
            total += 1
            cls = f"{status // 100}xx"
            classes[cls] = classes.get(cls, 0) + 1
            if slow is None or secs > slow[1]:
                slow = [path, secs]
        return "\n".join(lines) + ("\n" if lines else ""), {"requests": total, "by_class": classes, "slowest": slow}
    ref = _fill('''import re


def @fn@(text):
    pattern = re.compile(r'"[A-Z]+ (\\S+)" (\\d{3}) \\d+ ([0-9.]+)$')
    total, classes, slow = 0, {}, None
    for line in text.splitlines():
        m = pattern.search(line)
        if not m:
            continue
        path, status, secs = m.group(1), m.group(2), float(m.group(3))
        total += 1
        cls = status[0] + "xx"
        classes[cls] = classes.get(cls, 0) + 1
        if slow is None or secs > slow[1]:
            slow = [path, secs]
    return {"requests": total, "by_class": classes, "slowest": slow}
''', fn=fn)
    desc = ("an access log: `<ip> - - [<timestamp>] \"<METHOD> <path>\" <status> <bytes> <seconds>`. Return `{\"requests\": n, "
            "\"by_class\": {\"2xx\": n, ...} (classes that occur), \"slowest\": [path, seconds] of the slowest request (the first "
            "on a tie), or None for no requests}`.")
    wrong = ref.replace("secs > slow[1]", "secs >= slow[1]")
    return fn, desc, make, ref, wrong


def _l_steps(r):
    fn = r.choice(["summarize_pipeline", "step_summary", "read_ci_log", "pipeline_overview"])
    steps = ["checkout", "install", "lint", "build", "unit", "package", "upload"]

    def make(n):
        lines, total, slow, failed, bad = [], 0.0, None, None, False
        for i, name in enumerate(r.sample(steps, min(n, len(steps)))):
            secs = round(r.uniform(0.5, 90), 1)
            res = "ok" if bad or r.random() < 0.8 else "FAILED"
            if bad:
                res = "skipped"
                secs = 0.0
            if res == "FAILED":
                failed, bad = name, True
            lines.append(f"[step {i + 1}] {name} ... {res} {secs}s")
            total += secs
            if slow is None or secs > slow[1]:
                slow = [name, secs]
        return "\n".join(lines) + ("\n" if lines else ""), {"total_s": round(total, 1), "slowest": slow[0] if slow else None, "failed": failed}
    ref = _fill('''def @fn@(text):
    total, slow, failed = 0.0, None, None
    for line in text.splitlines():
        if not line.startswith("[step "):
            continue
        head, _, tail = line.partition(" ... ")
        name = head.split("] ", 1)[1]
        result, secs = tail.split()
        secs = float(secs.rstrip("s"))
        total += secs
        if slow is None or secs > slow[1]:
            slow = (name, secs)
        if result == "FAILED" and failed is None:
            failed = name
    return {"total_s": round(total, 1), "slowest": slow[0] if slow else None, "failed": failed}
''', fn=fn)
    desc = ("a CI log: `[step <n>] <name> ... <ok|FAILED|skipped> <seconds>s`. Return `{\"total_s\": sum of all seconds rounded to 1 "
            "decimal, \"slowest\": name of the step with most seconds (None for no steps), \"failed\": name of the first FAILED step "
            "or None}`.")
    wrong = ref.replace('round(total, 1)', "total")
    return fn, desc, make, ref, wrong


def _l_migrate(r):
    fn = r.choice(["summarize_migrations", "migration_report", "read_migrate_log", "migrate_overview"])
    names = ["add_index", "drop_legacy", "split_table", "backfill_ids", "add_column", "rename_key"]

    def make(n):
        lines, applied, skipped, failed, reason = [], [], 0, None, None
        for i in range(n):
            name = f"{i + 1:04d}_{r.choice(names)}"
            if failed is not None:
                break
            kind = r.choice(["applied", "applied", "skipped", "failed"])
            if kind == "applied":
                lines.append(f"applied {name} in {r.randint(2, 900)}ms")
                applied.append(name)
            elif kind == "skipped":
                lines.append(f"skipped {name} (already applied)")
                skipped += 1
            else:
                why = r.choice(["lock timeout", "duplicate key", "syntax error near ')'"])
                lines.append(f"FAILED {name}: {why}")
                failed, reason = name, why
        return "\n".join(lines) + ("\n" if lines else ""), {"applied": applied, "skipped": skipped, "failed": failed, "reason": reason}
    ref = _fill('''def @fn@(text):
    applied, skipped, failed, reason = [], 0, None, None
    for line in text.splitlines():
        if line.startswith("applied "):
            applied.append(line.split()[1])
        elif line.startswith("skipped "):
            skipped += 1
        elif line.startswith("FAILED ") and failed is None:
            failed, _, reason = line[len("FAILED "):].partition(": ")
    return {"applied": applied, "skipped": skipped, "failed": failed, "reason": reason or None}
''', fn=fn)
    desc = ("a migration run: `applied <name> in <n>ms`, `skipped <name> (already applied)`, or `FAILED <name>: <reason>`. Return "
            "`{\"applied\": [names in order], \"skipped\": n, \"failed\": name or None, \"reason\": text or None}`.")
    wrong = ref.replace('failed, _, reason = line[len("FAILED "):].partition(": ")', 'failed = line.split()[1].rstrip(":")')
    return fn, desc, make, ref, wrong


LOGS = [_l_pytest, _l_levels, _l_compiler, _l_access, _l_steps, _l_migrate]


def _parsed(r, k, kind: str):
    table, sizes, example = (LOGS, (0, 4, 7, 10, 13), (5, 8)) if kind == "log" else (DIFFS, (0, 1, 2, 3, 5), (2, 3))
    t = table[k % len(table)]
    fn, desc, make, ref, wrong = t(r)
    ns: dict = {}
    _exec(ref, ns)
    text, want = make(r.randint(*example))
    if ns[fn](text) != want:
        return None
    checks = []
    for n in sizes:
        t2, w2 = make(n)
        if ns[fn](t2) != w2:
            return None
        checks.append(f"{fn}({t2!r}) == {w2!r}")
    prompt = (f"Write a Python function `{fn}(text)` that summarizes {desc}\n\nExample input:\n\n```\n{text}```\n\n"
              f"For that input it returns `{want!r}`.\n\nReturn only the code.")
    return {"fn": fn, "prompt": prompt, "ref": ref, "wrong": wrong, "checks": list(dict.fromkeys(checks)),
            "template": t.__name__[3:]}


# --- shape: a diff summary, as the parser a model writes for it ---------------------------------------------

_BODY = ["def {n}(a, b):", "    return a + b", "x = {k}", "    if x is None:", "        raise ValueError(x)", "-- drop table old_{k};",
         "import os", "    return None", "class {N}:", "# note {k}"]


def _hunk_lines(r):
    lines = []
    for _ in range(r.randint(2, 6)):
        kind = r.choice([" ", "+", "+", "-"])
        text = r.choice(_BODY).format(n=r.choice(["load", "save", "merge"]), N=r.choice(["Store", "Cache"]), k=r.randint(1, 99))
        lines.append(kind + text)
    return lines


def _make_diff(r, n: int):
    """(text, files) for n files: each file is {path, status, added, removed, funcs}."""
    paths = r.sample(["src/app/main.py", "src/app/store.py", "src/lib/util.py", "tests/test_main.py", "docs/notes.txt", "scripts/run.sh",
                      "src/app/cache.py", "pkg/config.py"], n)
    out, text = [], []
    for p in paths:
        status = r.choice(["modified", "modified", "added", "deleted", "renamed"])
        old = p if status != "renamed" else p.replace(".py", "_old.py").replace(".txt", "_old.txt").replace(".sh", "_old.sh")
        head = [f"diff --git a/{old} b/{p}"]
        if status == "added":
            head += ["new file mode 100644", "index 0000000..1111111", "--- /dev/null", f"+++ b/{p}"]
        elif status == "deleted":
            head += ["deleted file mode 100644", "index 1111111..0000000", f"--- a/{old}", "+++ /dev/null"]
        elif status == "renamed":
            head += ["similarity index 90%", f"rename from {old}", f"rename to {p}", "index 1111111..2222222", f"--- a/{old}", f"+++ b/{p}"]
        else:
            head += ["index 1111111..2222222 100644", f"--- a/{old}", f"+++ b/{p}"]
        added = removed = 0
        funcs = []
        body = []
        for _ in range(r.randint(1, 3)):
            ctx = r.choice(["def load(self):", "def save(self, x):", "class Store:", "", "def merge(a, b):"])
            hl = _hunk_lines(r)
            if status == "added":
                hl = ["+" + h[1:] for h in hl]
            elif status == "deleted":
                hl = ["-" + h[1:] for h in hl]
            body.append(f"@@ -{r.randint(1, 90)},{len(hl)} +{r.randint(1, 90)},{len(hl)} @@ {ctx}".rstrip())
            body += hl
            added += sum(1 for h in hl if h[0] == "+")
            removed += sum(1 for h in hl if h[0] == "-")
            m = re.match(r"(?:def|class)\s+(\w+)", ctx)
            if m and m.group(1) not in funcs:
                funcs.append(m.group(1))
        text += head + body
        out.append({"path": p, "status": status, "added": added, "removed": removed, "funcs": funcs})
    return "\n".join(text) + "\n", out


def _d_counts(r):
    fn = r.choice(["diff_counts", "per_file_counts", "count_changes", "lines_changed"])
    ref = _fill('''def @fn@(text):
    out = {}
    path = None
    in_hunk = False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            path = line.split(" b/", 1)[1]
            out[path] = [0, 0]
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            out[path][0] += 1
        elif in_hunk and line.startswith("-"):
            out[path][1] += 1
    return {p: tuple(c) for p, c in out.items()}
''', fn=fn)
    desc = ("a unified `git diff`. Return `{path: (added, removed)}` for every file, counting only the lines inside hunks (the `+++` and "
            "`---` header lines are not changes, but a removed line whose text starts with `--` shows as `---` inside a hunk and "
            "is). The path is the new path.")
    wrong = ref.replace("in_hunk and line.startswith(\"-\")", "line.startswith(\"-\") and not line.startswith(\"---\")")

    def make(n):
        text, files = _make_diff(r, n) if n else ("", [])
        return text, {f["path"]: (f["added"], f["removed"]) for f in files}
    return fn, desc, make, ref, wrong


def _d_status(r):
    fn = r.choice(["file_status", "changed_files", "diff_status", "classify_files"])
    ref = _fill('''def @fn@(text):
    out = {}
    path = None
    for line in text.splitlines():
        if line.startswith("diff --git "):
            path = line.split(" b/", 1)[1]
            out[path] = "modified"
        elif line.startswith("new file mode"):
            out[path] = "added"
        elif line.startswith("deleted file mode"):
            out[path] = "deleted"
        elif line.startswith("rename to "):
            out[path] = "renamed"
    return out
''', fn=fn)
    desc = ("a unified `git diff`. Return `{path: status}` for every file where status is `added` (new file mode), `deleted` (deleted "
            "file mode), `renamed` (rename to) or `modified`; the path is the new path.")
    wrong = ref.replace('out[path] = "deleted"', 'out[path] = "removed"')

    def make(n):
        text, files = _make_diff(r, n) if n else ("", [])
        return text, {f["path"]: f["status"] for f in files}
    return fn, desc, make, ref, wrong


def _d_funcs(r):
    fn = r.choice(["touched_functions", "hunk_scopes", "changed_scopes", "functions_in_diff"])
    ref = _fill('''import re


def @fn@(text):
    out = []
    for line in text.splitlines():
        if not line.startswith("@@"):
            continue
        m = re.search(r"@@ [^@]*@@ (?:def|class)\\s+(\\w+)", line)
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out
''', fn=fn)
    desc = ("a unified `git diff`. Return the names of the functions and classes named after the second `@@` in the hunk headers "
            "(`@@ -1,4 +1,5 @@ def load(self):` gives `load`), each once, in order of first appearance; hunks with no such name add nothing.")
    wrong = ref.replace(" and m.group(1) not in out", "")

    def make(n):
        text, files = _make_diff(r, n) if n else ("", [])
        names = []
        for f in files:
            names += [x for x in f["funcs"] if x not in names]
        return text, names
    return fn, desc, make, ref, wrong


def _d_stat(r):
    fn = r.choice(["stat_line", "diff_stat", "shortstat", "summary_line"])
    ref = _fill('''def @fn@(text):
    files = added = removed = 0
    in_hunk = False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            files += 1
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            added += 1
        elif in_hunk and line.startswith("-"):
            removed += 1
    parts = [f"{files} file{'s' if files != 1 else ''} changed"]
    if added:
        parts.append(f"{added} insertion{'s' if added != 1 else ''}(+)")
    if removed:
        parts.append(f"{removed} deletion{'s' if removed != 1 else ''}(-)")
    return ", ".join(parts)
''', fn=fn)
    desc = ("a unified `git diff`. Return a line like git's shortstat: `3 files changed, 10 insertions(+), 4 deletions(-)`. Use the "
            "singular for exactly one (`1 file changed, 1 insertion(+)`), leave out an insertions or deletions part that is zero, and "
            "count only lines inside hunks.")
    wrong = ref.replace("    if added:\n", "    if True:\n")

    def make(n):
        text, files = _make_diff(r, n) if n else ("", [])
        a, d = sum(f["added"] for f in files), sum(f["removed"] for f in files)
        parts = [f"{len(files)} file{'s' if len(files) != 1 else ''} changed"]
        if a:
            parts.append(f"{a} insertion{'s' if a != 1 else ''}(+)")
        if d:
            parts.append(f"{d} deletion{'s' if d != 1 else ''}(-)")
        return text, ", ".join(parts)
    return fn, desc, make, ref, wrong


DIFFS = [_d_counts, _d_status, _d_funcs, _d_stat]

BUILDERS = {"edit": _edit, "tests": _tests, "refactor": _refactor,
            "log": lambda r, k: _parsed(r, k, "log"), "diff": lambda r, k: _parsed(r, k, "diff")}


def _finish(p: dict | None) -> dict | None:
    """The draw when its reference passes every check and its known-wrong answer fails at least one, else None."""
    if not p or len(p["checks"]) < 3 or not _grade(p["ref"], p["checks"]):
        return None
    if _grade(p["wrong"], p["checks"]) or ("lazy" in p and _grade(p["lazy"], p["checks"])):
        return None
    return p


def fetch(seed: int = SEED, count: int = COUNT) -> list[dict]:
    """The seeded draws, one row per case; a draw whose prompt repeats an earlier one, or whose controls fail, is drawn again."""
    out, seen, used = [], set(), {}
    for i in range(count):
        shape = ROUND[i % len(ROUND)]
        k = used.get(shape, 0)
        for attempt in range(60):
            r = random.Random(f"{_KEY}:{VERSION}:{seed}:{i}:{attempt}")
            p = _finish(BUILDERS[shape](r, k))
            if p and p["prompt"] not in seen:
                break
        else:
            raise ValueError(f"real_work item {i}: no usable draw in 60 attempts")
        seen.add(p["prompt"])
        used[shape] = k + 1
        out.append({"item": i, "seed": seed, "shape": shape, "stratum": f"{shape}-{p['template']}", **{
            x: p[x] for x in ("fn", "prompt", "ref", "wrong", "checks")}, **({"lazy": p["lazy"]} if "lazy" in p else {})})
    return out


def convert(row: dict) -> Imported:
    cid = f"real-work-{row['item']:04d}"
    att = provenance(sys.modules[__name__], row["item"], TRANSFORM, DATE)
    att.update(version=VERSION, seed=row["seed"], stratum=row["stratum"], shape=row["shape"], origin="synthetic")
    case = {"id": cid, "modality": LANE, "prompt": row["prompt"], "assert": {"checks": row["checks"]}, "attribution": att}
    note = f"# Imported by evals/importers from {SOURCE}: a deliberately wrong answer, never graded.\n"
    files = [("preamble.py", f"# Imported by evals/importers from {SOURCE}.\n{PREAMBLE}".encode("utf-8")),
             (f"wrong/{cid}.py", (note + row["wrong"]).encode("utf-8"))]
    if "lazy" in row:
        files.append((f"lazy/{cid}.py", (note + row["lazy"]).encode("utf-8")))
    return Imported(case, row["ref"], files=tuple(files))


def _beside(case, folder: str) -> str:
    return (case.source.parent / folder / f"{case.id}.py").read_text(encoding="utf-8")


#: The negative control: the reference must pass; the known-wrong answer and an empty one must not.
RESPONDERS = {
    "reference": lambda case: _beside(case, "reference"),
    "wrong": lambda case: _beside(case, "wrong"),
    "empty": lambda case: "pass\n",
}


def passes(case, answer: str) -> bool:
    from harness.checks import code
    return code.check(answer, case.assertions["checks"], preamble=case.preamble).ok
