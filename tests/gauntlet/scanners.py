"""Repo-wide scans for the tier-1 classes only this repo has; the generic ones are gauntlet.scanners (#492 C, #1785)."""

import ast
import re
from pathlib import Path

from gauntlet.scanners import _call_name, _code_lines, _parse


_TIMEOUTS = {"TimeoutExpired", "TimeoutException", "ReadTimeout", "ConnectTimeout", "TimeoutError", "timeout",
             "AudioTimeout", "ServeStartTimeout"}
#: An exception caught here may be a timeout: parent -> the timeout subclass a handler must catch first.
_TIMEOUT_PARENTS = {"AudioError": "AudioTimeout"}


def _final_name(node):
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None


def _classed(call):
    if any(k.arg in ("failure_class", None) for k in call.keywords):
        return True
    return (_final_name(call.func) or "").endswith("CompletionError") and len(call.args) >= 2


def _caught(h):
    types = h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]
    return {_final_name(t) for t in types}


def _unclassed(body, rel):
    """Raises of a runner error, and failing results returned, that carry no failure_class."""
    out = []
    for n in (m for stmt in body for m in ast.walk(stmt)):
        if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call):
            callee = _final_name(n.exc.func) or ""
            if callee.endswith(("RunnerError", "CompletionError")) and not _classed(n.exc):
                out.append(f"{rel}:{n.lineno}: a timeout raised with no failure_class")
        elif isinstance(n, ast.Return) and isinstance(n.value, ast.Call) and n.value.args:
            first = n.value.args[0]
            if isinstance(first, ast.Constant) and first.value is False and not _classed(n.value):
                out.append(f"{rel}:{n.lineno}: a timeout returned as a failing result with no failure_class")
    return out


def _timeout_test(test):
    return any(isinstance(c, ast.Call) and _final_name(c.func) == "isinstance" and len(c.args) == 2
               and any(_final_name(t) in _TIMEOUTS for t in
                       (c.args[1].elts if isinstance(c.args[1], ast.Tuple) else [c.args[1]]))
               for c in ast.walk(test))


def unclassed_timeouts(text, rel):
    """A timeout handler, isinstance branch, or timeout-parent handler that raises or returns with no failure_class (#693)."""
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    for t in ast.walk(tree):
        if not isinstance(t, ast.Try):
            continue
        before = set()
        for h in t.handlers:
            if h.type is None:
                continue
            names = _caught(h)
            if names & _TIMEOUTS:
                out += _unclassed(h.body, rel)
            elif any(p in names and c not in before for p, c in _TIMEOUT_PARENTS.items()):
                out += [f for f in _unclassed(h.body, rel) if "returned" in f]
            for n in (m for stmt in h.body for m in ast.walk(stmt)):
                if isinstance(n, ast.If) and _timeout_test(n.test):
                    out += _unclassed(n.body, rel)
            before |= names
    return sorted(set(out), key=lambda f: int(f.split(":")[1]))


# The one place the live home may be derived; everything else asks it, so conftest's redirect reaches it.
LIVE_HOME_OWNER = "harness/paths.py"
_LIVE_DIR = "localharness"


def _is_home(node):
    if not isinstance(node, ast.Call):
        return False
    name = _call_name(node)
    if name == "home":
        return True
    return (name == "expanduser" and node.args and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "~")


def _strings(nodes):
    return [n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _div_chain(node):
    parts = []
    while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        parts.append(node.right)
        node = node.left
    return node, parts


def _names_live_dir(strings):
    return bool(strings) and strings[0].strip("/").split("/")[0] == _LIVE_DIR


def _calls_paths(node):
    return any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
               and isinstance(c.func.value, ast.Name) and c.func.value.id == "paths"
               for c in ast.walk(node))


def _import_time(tree):
    for stmt in tree.body:
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None and _calls_paths(stmt.value):
            yield stmt.lineno, "resolves a live path at import, before any test can redirect it"
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in stmt.args.defaults + [k for k in stmt.args.kw_defaults if k is not None]:
                if _calls_paths(d):
                    yield d.lineno, "a default argument resolves a live path at import"


def live_home_python(text, rel):
    if rel == LIVE_HOME_OWNER:
        return []
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    found = list(_import_time(tree))
    why = "derives the live home outside harness/paths.py, so LOCALHARNESS_HOME cannot redirect it"
    for n in ast.walk(tree):
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div):
            base, parts = _div_chain(n)
            if _is_home(base) and _names_live_dir(_strings(reversed(parts))):
                found.append((n.lineno, why))
        elif isinstance(n, ast.Call) and _call_name(n) == "join" and n.args and _is_home(n.args[0]) \
                and _names_live_dir(_strings(n.args[1:])):
            found.append((n.lineno, why))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith("~/" + _LIVE_DIR):
            found.append((n.lineno, why))
    return out + [f"{rel}:{line}: {w}" for line, w in sorted(set(found))]


_SH_DEFAULTED = re.compile(r"\$\{LOCALHARNESS_HOME:-[^}]*\}")
_SH_LIVE = re.compile(r"(?:\$HOME|\$\{HOME\}|~)/" + _LIVE_DIR + r"\b")


def live_home_shell(text, rel):
    return [f"{rel}:{n}: names the live home instead of ${{LOCALHARNESS_HOME:-...}}"
            for n, line in _code_lines(text) if _SH_LIVE.search(_SH_DEFAULTED.sub("", line))]


_SH_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z_0-9]*)\1")
_SH_TOKEN_END = set(" \t\n;&|()<>\"'`$\\{}")
_SH_WHY = "a bare case arm inside $( ) is a syntax error on bash 3.2; open it with ( or move the case to a function"


class _Sub:
    def __init__(self, depth):
        self.depth = depth
        self.cases = []


class _ShLexer:
    """Walks shell text for `case` arms inside a command substitution; quotes, comments and heredocs are skipped."""

    def __init__(self, text):
        self.text, self.n, self.bare, self.open_at = text, len(text), [], None

    def line(self, i):
        return self.text.count("\n", 0, i) + 1

    def quoted(self, i, quote):
        while i < self.n:
            c = self.text[i]
            if c == "\\" and quote == '"':
                i += 2
            elif c == quote:
                return i + 1
            elif quote == '"' and self.text.startswith("$(", i):
                i = self.substitution(i)
            elif quote == '"' and self.text.startswith("${", i):
                i = self.braces(i + 2)
            else:
                i += 1
        return i

    def substitution(self, i):
        arith = self.text.startswith("$((", i)
        return self.walk(i + (3 if arith else 2), _Sub(2 if arith else 1), i)

    def braces(self, i):
        depth = 1
        while i < self.n and depth:
            c = self.text[i]
            if c == "\\":
                i += 2
                continue
            if c in "'\"":
                i = self.quoted(i + 1, c)
                continue
            if self.text.startswith("$(", i):
                i = self.substitution(i)
                continue
            depth += (c == "{") - (c == "}")
            i += 1
        return i

    def heredocs(self, i, pending):
        for delim in pending:
            while i < self.n:
                end = self.text.find("\n", i)
                end = self.n if end < 0 else end
                done = self.text[i:end].strip() == delim
                i = end + 1
                if done:
                    break
        return i

    def word(self, i, sub):
        j = i
        while j < self.n and self.text[j] not in _SH_TOKEN_END:
            j += 1
        token, cases = self.text[i:j], sub.cases if sub else []
        if cases and cases[-1] in ("pat", "explicit"):
            if token == "esac" and cases[-1] == "pat":
                cases.pop()
        elif token == "case" and sub:
            cases.append("word")
        elif token == "in" and cases and cases[-1] == "word":
            cases[-1] = "pat"
        elif token == "esac" and cases and cases[-1] == "body":
            cases.pop()
        return max(j, i + 1)

    def walk(self, i, sub, opened=0):
        pending, text = [], self.text
        while i < self.n:
            c = text[i]
            if c == "\\":
                i += 2
            elif c in "'\"":
                i = self.quoted(i + 1, c)
            elif c == "`":
                end = text.find("`", i + 1)
                i = self.n if end < 0 else end + 1
            elif c == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
                end = text.find("\n", i)
                i = self.n if end < 0 else end
            elif c == "\n":
                i = self.heredocs(i + 1, pending)
                pending = []
            elif text.startswith("<<", i) and not text.startswith("<<<", i) and _SH_HEREDOC.match(text, i):
                m = _SH_HEREDOC.match(text, i)
                pending.append(m.group(2))
                i = m.end()
            elif text.startswith("$(", i) or text[i:i + 2] in ("<(", ">("):
                i = self.substitution(i) if c == "$" else self.walk(i + 2, _Sub(1), i)
            elif text.startswith("${", i):
                i = self.braces(i + 2)
            elif sub is None:
                i += 1
            elif c == "(":
                if sub.cases and sub.cases[-1] == "pat":
                    sub.cases[-1] = "explicit"
                else:
                    sub.depth += 1
                i += 1
            elif c == ")":
                if sub.cases and sub.cases[-1] in ("pat", "explicit"):
                    if sub.cases[-1] == "pat":
                        self.bare.append(self.line(i))
                    sub.cases[-1] = "body"
                else:
                    sub.depth -= 1
                    if sub.depth == 0:
                        return i + 1
                i += 1
            elif text.startswith(";;", i) or text.startswith(";&", i):
                if sub.cases and sub.cases[-1] == "body":
                    sub.cases[-1] = "pat"
                i += 2
            elif c.isalpha():
                i = self.word(i, sub)
            else:
                i += 1
        if sub is not None:
            self.open_at = self.open_at or self.line(opened)
        return i


def bare_case_arms(text, rel):
    lexer = _ShLexer(text)
    lexer.walk(0, None)
    found = [f"{rel}:{n}: {_SH_WHY}" for n in lexer.bare]
    if lexer.open_at:
        found.append(f"{rel}:{lexer.open_at}: a command substitution never closes, so it was not scanned")
    return found


OFFLINE_OWNER = ("harness/env.py", {"online", "apply"})
_OFFLINE = "HF_HUB_OFFLINE"
_ENV_WRITERS = {"setdefault", "pop", "update", "__setitem__", "__delitem__"}


def _is_environ(node):
    return (isinstance(node, ast.Attribute) and node.attr == "environ") or (
        isinstance(node, ast.Name) and node.id == "environ")


def _names_offline(node):
    return isinstance(node, ast.Constant) and node.value == _OFFLINE


def _flips_offline(n):
    if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
        targets = n.targets if isinstance(n, (ast.Assign, ast.Delete)) else [n.target]
        return any((isinstance(t, ast.Subscript) and _is_environ(t.value) and _names_offline(t.slice))
                   or (isinstance(t, ast.Attribute) and t.attr == _OFFLINE) for t in targets)
    if not isinstance(n, ast.Call):
        return False
    name = _call_name(n)
    named = any(_names_offline(a) for a in n.args) or any(k.arg == _OFFLINE for k in n.keywords)
    if name in _ENV_WRITERS and isinstance(n.func, ast.Attribute) and _is_environ(n.func.value):
        return named
    return name in ("putenv", "unsetenv", "setattr") and named


def offline_flips(text, rel):
    """Writes to HF_HUB_OFFLINE outside harness.env.online(): huggingface_hub read it at import (#931)."""
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    exempt = set()
    if rel == OFFLINE_OWNER[0]:
        for f in tree.body:
            if isinstance(f, ast.FunctionDef) and f.name in OFFLINE_OWNER[1]:
                exempt |= {id(x) for x in ast.walk(f)}
    lines = sorted({n.lineno for n in ast.walk(tree) if id(n) not in exempt and _flips_offline(n)})
    return out + [f"{rel}:{line}: sets HF_HUB_OFFLINE by hand; huggingface_hub read it at import, "
                  "so lift it with harness.env.online()" for line in lines]


LISTING_OWNER = "harness/variants.py"


def _names_siblings(node):
    return any((isinstance(x, ast.Name) and "sibling" in x.id.lower())
               or (isinstance(x, ast.Attribute) and x.attr == "siblings")
               or (isinstance(x, ast.Constant) and x.value == "siblings") for x in ast.walk(node))


def _reads_size(node):
    return any((isinstance(x, ast.Constant) and x.value == "size")
               or (isinstance(x, ast.Attribute) and x.attr == "size") for x in ast.walk(node))


def _sizes_of_siblings(node):
    return (isinstance(node, (ast.GeneratorExp, ast.ListComp))
            and any(_names_siblings(g.iter) for g in node.generators) and _reads_size(node.elt))


def listing_sums(text, rel):
    """A whole HF listing's sizes added up outside harness/variants.py, the one place a listing is sized (#964)."""
    if rel == LISTING_OWNER:
        return []
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    named = {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and _sizes_of_siblings(n.value)
             for t in n.targets if isinstance(t, ast.Name)}
    lines = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and _call_name(n) == "sum" and n.args:
            a = n.args[0]
            if _sizes_of_siblings(a) or (isinstance(a, ast.Name) and a.id in named):
                lines.add(n.lineno)
        elif isinstance(n, ast.For) and _names_siblings(n.iter):
            lines |= {x.lineno for x in ast.walk(n) if isinstance(x, ast.AugAssign)
                      and isinstance(x.op, ast.Add) and _reads_size(x.value)}
    return out + [f"{rel}:{line}: adds up a listing's file sizes; size it through harness.variants "
                  "(inspect.size_listing) so every reader reports the variant inspect runs" for line in sorted(lines)]


AUDIT_FILE = "harness/live_audit.py"
LOOP_FILE = "harness/commands/loop.py"


def _top_functions(tree):
    return {f.name: f for f in tree.body if isinstance(f, ast.FunctionDef)}


def _calls(node):
    return {_call_name(n) for n in ast.walk(node) if isinstance(n, ast.Call)} - {""}


def _reach(names, store):
    seen, todo = set(), [n for n in names if n in store]
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo += [n for n in _calls(store[name]) if n in store]
    return seen


def _walked(func):
    return {_call_name(n.iter) for n in ast.walk(func)
            if isinstance(n, (ast.For, ast.comprehension)) and isinstance(n.iter, ast.Call)} - {""}


def _assigned(tree, name):
    return next((n.value for n in tree.body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)), None)


def _marks(func):
    return {n.args[0].attr for n in ast.walk(func) if isinstance(n, ast.Call) and _call_name(n) == "mark"
            and n.args and isinstance(n.args[0], ast.Attribute)}


def unwaited_repairs(audit, loop, stores):
    """live_audit checks a loop step repairs, where REPAIRED_BY names no heartbeat key that step marks (#972)."""
    atree, out = _parse(audit, AUDIT_FILE)
    ltree, more = _parse(loop, LOOP_FILE)
    out += more
    store = {}
    for rel, text in stores.items():
        tree, more = _parse(text, rel)
        out += more
        store.update(_top_functions(tree) if tree else {})
    if atree is None or ltree is None:
        return out
    verdicts = _assigned(atree, "VERDICTS")
    names = [e.value for e in verdicts.elts] if isinstance(verdicts, ast.Tuple) else []
    table = _assigned(atree, "REPAIRED_BY")
    waits = {k.value: v.attr for k, v in zip(table.keys, table.values)} if isinstance(table, ast.Dict) else {}
    checks = _top_functions(atree)
    # A step repairs the queries whose rows a store function it reaches walks, not every helper it shares.
    steps = {name: (set().union(*(_walked(store[w]) for w in _reach(_calls(f), store))), _marks(f))
             for name, f in _top_functions(ltree).items()}
    for name in names:
        check = checks.get(f"_{name}")
        if check is None:
            continue
        asks = {n for n in _calls(check) if n in store}
        repairs = {step: marked for step, (reach, marked) in steps.items() if asks & reach}
        if not repairs:
            continue
        if name not in waits:
            out.append(f"{AUDIT_FILE}:{check.lineno}: {name} is repaired by the loop's {', '.join(sorted(repairs))}; "
                       "name the heartbeat key it waits on in REPAIRED_BY, or it gates on a backlog from the deploy")
        elif not any(waits[name] in marked for marked in repairs.values()):
            out.append(f"{AUDIT_FILE}:{check.lineno}: {name} waits on heartbeat.{waits[name]}, which its repair "
                       f"{', '.join(sorted(repairs))} never marks")
    return out


#: Namespaces spread from the very parser the callee's verb reads; "rel:function->callee" -> why. #974.
SAME_PARSER = {
    "harness/commands/loop.py:_tier->cmd_discover":
        "a is the namespace `soh discover --loop` parsed, handed back to soh discover with one tier flag set",
    "harness/commands/loop.py:_screen->cmd_discover":
        "a is the namespace `soh discover --loop` parsed, handed back to soh discover for its screen tier",
    "harness/commands/discover.py:_report_sweep->cmd_discover":
        "a is soh discover's own namespace, re-dispatched one source tier at a time",
}
_VERB = re.compile(r"^(?:cmd_|_report_)")


def _is_namespace(node):
    return isinstance(node, ast.Call) and _call_name(node) == "Namespace"


def _another_verb(call):
    f = call.func
    return bool(_VERB.match(_call_name(call))) or (
        isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id.endswith("_cmd"))


def namespace_handoffs(text, rel):
    """Every argparse.Namespace built by hand and passed to a verb: [(rel:function->callee, line)]."""
    tree, _ = _parse(text, rel)
    if tree is None:
        return []
    out = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        bound = sorted((n.lineno, t.id, n.value) for n in ast.walk(fn) if isinstance(n, ast.Assign)
                       for t in n.targets if isinstance(t, ast.Name))

        def last(name, before):
            values = [v for line, i, v in bound if i == name and line < before]
            return values[-1] if values else None

        for n in ast.walk(fn):
            if not (isinstance(n, ast.Call) and _another_verb(n)):
                continue
            for arg in list(n.args) + [k.value for k in n.keywords]:
                value = last(arg.id, n.lineno) if isinstance(arg, ast.Name) else arg
                if value is not None and _is_namespace(value):
                    out.append((f"{rel}:{fn.name}->{_call_name(n)}", value.lineno))
    return out


def handmade_namespaces(text, rel):
    return [f"{rel}:{line}: {key.partition(':')[2]} is handed a hand-made argparse.Namespace, which carries only "
            f"the fields its writer thought of; build it with common.parsed(<verb>, ...)"
            for key, line in namespace_handoffs(text, rel) if key not in SAME_PARSER]


_CLOCKS = {"perf_counter", "perf_counter_ns", "monotonic", "monotonic_ns", "time", "time_ns"}
_KEEPS_MEASURE = {"abs", "round", "float", "int", "min", "max", "sum"}
_DURATION = re.compile(r"^(?:took|elapsed|wall\w*|seconds|duration\w*|ttft\w*|\w+_s)$")
# Durations a fake clock or an estimate produces, so a load cannot move them: "rel:function" -> why.
WALL_BOUND_WAIVERS = {
    "tests/test_busy_wait_timing_776.py:test_a_best_of_row_stays_under_one_poll_when_its_pool_threads_wait":
        "FakeTime clock: the row's seconds are fake time the replies add, never the machine's",
    "tests/test_busy_wait_timing_776.py:test_a_craft_case_deadline_is_not_spent_by_a_busy_wait":
        "Clock patched onto agent and craft_runner time: the wall is fake time",
    "tests/test_busy_wait_timing_776.py:test_a_repo_repair_case_deadline_and_wall_leave_out_a_busy_wait":
        "Clock patched onto agent and repo_repair time: the seconds are fake time",
    "tests/test_cold_price_2610.py:test_a_cold_four_b_best_of_prices_within_three_times_the_real_runs":
        "Priced seconds from stored rows are compared with the stored real run times; nothing is timed",
    "tests/test_over_budget_796.py:test_a_receipt_at_a_smaller_reply_budget_bounds_the_incumbent":
        "incumbent_s is an estimate from stored rows, compared with another estimate; nothing is timed",
}


def _clock_call(node):
    f = node.func if isinstance(node, ast.Call) else None
    if isinstance(f, ast.Attribute):
        return f.attr in _CLOCKS and isinstance(f.value, ast.Name) and f.value.id == "time"
    return isinstance(f, ast.Name) and f.id in _CLOCKS - {"time", "time_ns"}


def _stamp(node, stamps):
    if _clock_call(node) or (isinstance(node, ast.Name) and node.id in stamps):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
        return _stamp(node.left, stamps) and isinstance(node.right, ast.Constant)
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and (
        _stamp(node.left, stamps) != _stamp(node.right, stamps))


def _duration_named(node):
    key = node.slice if isinstance(node, ast.Subscript) else None
    name = (node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute)
            else key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else "")
    return bool(_DURATION.match(name))


def _duration(node, stamps, spans):
    if (isinstance(node, ast.Name) and node.id in spans) or _duration_named(node):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub) and not _stamp(node, stamps) and (
            _stamp(node.left, stamps) or _stamp(node.right, stamps)):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
        return _duration(node.left, stamps, spans) or _duration(node.right, stamps, spans)
    if isinstance(node, ast.UnaryOp):
        return _duration(node.operand, stamps, spans)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _KEEPS_MEASURE:
        return any(_duration(a, stamps, spans) for a in node.args)
    return False


def _bound_names(fn, holds):
    names, grew = set(), True
    while grew:
        grew = False
        for n in ast.walk(fn):
            value = n.value if isinstance(n, (ast.Assign, ast.AnnAssign)) else None
            if value is None or not holds(value, names):
                continue
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            new = {t.id for t in targets if isinstance(t, ast.Name)} - names
            names |= new
            grew = grew or bool(new)
    return names


def wall_bounds(text, rel, waivers=None):
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    waivers = WALL_BOUND_WAIVERS if waivers is None else waivers
    found, waived = set(), set()
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        stamps = _bound_names(fn, _stamp)
        spans = _bound_names(fn, lambda v, names: _duration(v, stamps, names))
        for a in ast.walk(fn):
            if not isinstance(a, ast.Assert):
                continue
            for c in (n for n in ast.walk(a.test) if isinstance(n, ast.Compare)):
                sides = [c.left, *c.comparators]
                for left, op, right in zip(sides, c.ops, sides[1:]):
                    ld, rd = _duration(left, stamps, spans), _duration(right, stamps, spans)
                    if ld != rd and isinstance(op, (ast.Gt, ast.GtE) if rd else (ast.Lt, ast.LtE)):
                        (waived if f"{rel}:{fn.name}" in waivers else found).add(c.lineno)
    return out + [f"{rel}:{line}: an upper bound on measured wall time fails on a loaded machine; assert order, "
                  f"a count, a lower bound or a structural fact, or inject the clock"
                  for line in sorted(found - waived)]


def _runs_pytest(node):
    return any(isinstance(n, (ast.List, ast.Tuple)) and any(
        isinstance(a, ast.Constant) and a.value == "-m" and isinstance(b, ast.Constant) and b.value == "pytest"
        for a, b in zip(n.elts, n.elts[1:])) for n in ast.walk(node))


def _is_nested_run_mark(node):
    return any(isinstance(n, ast.Attribute) and n.attr == "nested_run" for n in ast.walk(node))


def _is_fixture(node):
    return any(isinstance(n, ast.Attribute) and n.attr == "fixture" for n in ast.walk(node))


def nested_pytest(text, rel):
    """A test that starts a pytest bounds each run by NESTED_RUN_S and carries the nested_run mark (#2490)."""
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    funcs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    file_marked = any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in n.targets)
                      and _is_nested_run_mark(n.value) for n in tree.body)
    marked = lambda fn: file_marked or any(_is_nested_run_mark(d) for d in fn.decorator_list)
    starters = {fn.name for fn in funcs if _runs_pytest(fn)}
    calls = {fn.name: {n.func.id for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
             for fn in funcs}
    while any(name not in starters and used & starters for name, used in calls.items()):
        starters |= {name for name, used in calls.items() if used & starters}
    for fn in funcs:
        if _runs_pytest(fn):
            bounds = [k for n in ast.walk(fn) if isinstance(n, ast.Call) for k in n.keywords if k.arg == "timeout"]
            for k in bounds or [fn]:
                v = getattr(k, "value", None)
                if getattr(v, "attr", getattr(v, "id", "")) != "NESTED_RUN_S":
                    out.append(f"{rel}:{k.lineno}: a nested pytest in {fn.name} needs timeout=conftest.NESTED_RUN_S, "
                               f"sized for a loaded machine")
        if any(_is_fixture(d) for d in fn.decorator_list) and fn.name in starters and not file_marked:
            out.append(f"{rel}:{fn.lineno}: fixture {fn.name} starts a nested pytest, so the file needs "
                       f"pytestmark = pytest.mark.nested_run")
        if fn.name.startswith("test_") and fn.name in starters and not marked(fn):
            out.append(f"{rel}:{fn.lineno}: {fn.name} starts a nested pytest, so it needs @pytest.mark.nested_run: "
                       f"the hang-watch would end its worker at the plain limit")
    return out


_CHILD_CALLS = {"subprocess.run", "subprocess.check_output", "subprocess.check_call", "subprocess.call", "sp.run", "_bounded"}


def _is_number(v):
    return isinstance(v, ast.Constant) and isinstance(v.value, (int, float)) and not isinstance(v.value, bool)


def fixed_child_timeout(text, rel):
    """A child process a test starts is bounded by conftest.CHILD_RUN_S, never a fixed number of seconds (#2616)."""
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    handled = [(n.lineno, n.end_lineno) for n in ast.walk(tree)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and "TimeoutExpired" in ast.unparse(n)]
    lines = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and (ast.unparse(n.func) in _CHILD_CALLS or (
                isinstance(n.func, ast.Attribute) and n.func.attr in ("communicate", "wait")
                and ast.unparse(n.func.value) != "reaping")):
            lines |= {k.value.lineno for k in n.keywords if k.arg == "timeout" and _is_number(k.value)}
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                isinstance(c, ast.Call) and ast.unparse(c.func) in _CHILD_CALLS | {"subprocess.Popen"} for c in ast.walk(n)):
            a = n.args
            pairs = list(zip(a.args[len(a.args) - len(a.defaults):], a.defaults)) + list(zip(a.kwonlyargs, a.kw_defaults))
            lines |= {d.lineno for arg, d in pairs if "timeout" in arg.arg and d is not None and _is_number(d)}
    return [f"{rel}:{line}: a fixed number of seconds bounds a child on a loaded machine; use timeout=conftest.CHILD_RUN_S"
            for line in sorted(lines) if not any(a <= line <= b for a, b in handled)]


# An option or subcommand that runs an eval or a probe; each is homed (calls paths.eval_home) or waived with a reason.
_EVAL_NAME = re.compile(r"^(?:--)?(?:[a-z]+-)*(?:evals?|probes?|redo|controls?|calibrate|self-?test|sensitivity|canary|chaos)$")
#: "<file> <parser variable> <option or subcommand>" -> the handler file that calls paths.eval_home. #1346
EVAL_HOMED = {
    "evals/analysis/demand/__main__.py p --controls": "evals/analysis/demand/__main__.py",
    "evals/claims_judge.py ap action=calibrate": "evals/claims_judge.py",
    "evals/importers/history.py ap --probes": "evals/importers/history.py",
    "evals/importers/transcripts.py ap --probes": "evals/importers/transcripts.py",
    "harness/cli.py d --control": "harness/commands/discover.py",
    "harness/commands/ask.py p --eval": "harness/commands/ask.py",
    "harness/commands/ask.py p --redo": "harness/commands/ask.py",
    "harness/commands/spans.py p --eval": "harness/commands/spans.py",
    "harness/commands/spans.py p --redo": "harness/commands/spans.py",
    "harness/cli.py kbf_how --eval": "harness/commands/kb_filter.py",
    "harness/cli.py sub sensitivity": "harness/commands/lanes.py",
    "harness/slot_probe.py __main__": "harness/slot_probe.py",
}
#: Same keys -> why the entry may write the store of the home it runs in. #1346
EVAL_WAIVED = {
    "harness/serving_probe.py __main__": "runs on the probe machine with no home; it writes only its own rows file (#2320)",
    "harness/status_probe.py __main__": "monit's probe reads the live status page and writes no row (#2310)",
    "harness/cli.py pin action=probe": "times the live interactive server, which only the live home's plan names; its delegations are tagged internal, never work (#1561)",
    "harness/cli.py d --no-control": "skips the control: the judge's scores are the work",
    "harness/cli.py sub canary": "plants run in their own homes (canary.child_env); the parent writes a lease only",
    "harness/cli.py sub chaos": "scenarios run in chaos.scratch_home; the machine lock is a lease, not work",
    "harness/cli.py bch --probe": "contamination probes are the measurement adoption reads",
    "harness/cli.py bch --calibrate": "reads a read-only store and writes none",
    "harness/cli.py cas action=control": "writes the case validation files evals.run reads; no store rows",
    "harness/cli.py stg action=controls": "no store write",
    "harness/commands/vision.py act probe": "the vision reference row: files under runs, no store write",
    "harness/hf_task.py sub vision-probe": "a venv child that writes a predictions file",
    "scripts/pool-full-probe.py __main__": "stdlib only; with-gpu-lock's lease is coordination, not work",
}


def _parser_var(call):
    f = call.func
    return f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else "?"


def eval_entry_points(text, rel):
    """(line, key) for each argparse option, subcommand or action choice that names an eval or probe."""
    tree, _ = _parse(text, rel)
    if tree is None:
        return []
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call) or _call_name(n) not in ("add_argument", "add_parser"):
            continue
        names = [s for s in _strings(n.args) if _EVAL_NAME.match(s)]
        for k in n.keywords:
            if k.arg == "choices" and isinstance(k.value, (ast.Tuple, ast.List, ast.Set)):
                names += [f"{_strings(n.args)[0] if _strings(n.args) else '?'}={s}"
                          for s in _strings(k.value.elts) if _EVAL_NAME.match(s)]
        out += [(n.lineno, f"{rel} {_parser_var(n)} {s}") for s in names]
    if _EVAL_NAME.match(Path(rel).stem.replace("_", "-")):
        out += [(n.lineno, f"{rel} __main__") for n in tree.body if isinstance(n, ast.If) and _is_main(n.test)]
    return out


def eval_entry_keys(text, rel):
    return [key for _, key in eval_entry_points(text, rel)]


def _is_main(test):
    return (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__"
            and _strings(test.comparators) == ["__main__"])


def unhomed_evals(text, rel, homed=None, waived=None):
    homed = EVAL_HOMED if homed is None else homed
    waived = EVAL_WAIVED if waived is None else waived
    return [f"{rel}:{line}: {key!r} runs an eval or probe in whatever home it is given, the live one by default; "
            f"call paths.eval_home in its handler and list it in EVAL_HOMED, or waive it in EVAL_WAIVED"
            for line, key in eval_entry_points(text, rel) if key not in homed and key not in waived]


def _sniffs(n):
    if isinstance(n, ast.Attribute) and n.attr == "__module__":
        return True
    if (isinstance(n, ast.Call) and _call_name(n) in ("getattr", "hasattr") and len(n.args) > 1
            and isinstance(n.args[1], ast.Constant) and n.args[1].value == "__module__"):
        return True
    if isinstance(n, ast.Compare) and any(isinstance(o, (ast.Is, ast.IsNot)) for o in n.ops):
        sides = [n.left, *n.comparators]
        return bool({s.attr for s in sides if isinstance(s, ast.Attribute)}
                    & {s.id for s in sides if isinstance(s, ast.Name)})
    return False


def double_sniffs(text, rel):
    """Production code that asks whether a name is a test double: a __module__ read, or `pkg.f is f`. #1437."""
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    return out + [f"{rel}:{line}: tells a stand-in from the real function; name the machine (or the fact) at its seam "
                  f"instead, so production code has one path" for line in sorted({n.lineno for n in ast.walk(tree) if _sniffs(n)})]


#: The names a test once replaced to change which machine this is; the seam is environment.identity. #1437.
MACHINE_STAND_INS = ("this_machine", "this_fingerprint")


def machine_stand_ins(text, rel):
    """A test that replaces this_machine or this_fingerprint instead of naming the machine at the seam. #1437."""
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and _call_name(n) == "setattr" and n.args):
            continue
        name = n.args[1] if len(n.args) > 1 and not isinstance(n.args[0], ast.Constant) else n.args[0]
        if isinstance(name, ast.Constant) and str(name.value).rsplit(".", 1)[-1] in MACHINE_STAND_INS:
            out.append(f"{rel}:{n.lineno}: replaces {name.value}; name the machine with conftest machine_is or "
                       f"machine_has, which reach it through environment.identity")
    return out


UNDO_OWNER = "tests/test_live_store_pytest_1826.py"
_GUARD = "SOHOT_TEST_LIVE"


def _names(arg, attr, const):
    return (isinstance(arg, ast.Constant) and arg.value == const) or (isinstance(arg, ast.Attribute) and arg.attr == attr)


def undone_home_pins(text, rel):
    """monkeypatch.undo() with no setenv of LOCALHARNESS_HOME after it, or a test that lifts the live-store guard. #1826."""
    if rel == UNDO_OWNER:
        return []
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    found = set()
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        pending = None
        for c in sorted((n for n in ast.walk(fn) if isinstance(n, ast.Call)), key=lambda c: (c.lineno, c.col_offset)):
            name = _call_name(c)
            if name == "undo" and not c.args and isinstance(c.func, ast.Attribute):
                if pending is not None:
                    found.add((pending, "monkeypatch.undo() drops conftest's LOCALHARNESS_HOME; setenv it again after"))
                pending = c.lineno
            elif name == "setenv" and c.args and _names(c.args[0], "ENV_VAR", "LOCALHARNESS_HOME"):
                pending = None
            if name in ("setenv", "delenv", "pop", "__delitem__") and c.args and _names(c.args[0], "GUARD_ENV", _GUARD):
                found.add((c.lineno, f"lifts {_GUARD}, the guard that keeps a test off the live store"))
        if pending is not None:
            found.add((pending, "monkeypatch.undo() drops conftest's LOCALHARNESS_HOME; setenv it again after"))
    return out + [f"{rel}:{line}: {why}" for line, why in sorted(found)]


CONFTEST = Path(__file__).resolve().parent.parent / "conftest.py"


def _module_of(rel):
    parts = list(Path(rel).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _import_aliases(nodes, mod="", is_pkg=False):
    out = {}
    for n in nodes:
        if isinstance(n, ast.Import):
            for a in n.names:
                out[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                up = mod.split(".")[:len(mod.split(".")) - n.level + (1 if is_pkg else 0)]
                base = ".".join(up + ([n.module] if n.module else []))
            for a in n.names:
                out[a.asname or a.name] = f"{base}.{a.name}"
    return out


def _dotted(node, aliases, mod=None):
    if isinstance(node, ast.Name):
        return aliases.get(node.id) or (f"{mod}.{node.id}" if mod is not None else None)
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value, aliases)
        return f"{base}.{node.attr}" if base else None
    return None


def _is_autouse(fn):
    return any(isinstance(d, ast.Call) and _call_name(d) == "fixture"
               and any(k.arg == "autouse" and isinstance(k.value, ast.Constant) and k.value.value is True
                       for k in d.keywords) for d in fn.decorator_list)


def _loop_names(fn):
    out = {}
    for n in ast.walk(fn):
        if isinstance(n, ast.For) and isinstance(n.target, ast.Name) and isinstance(n.iter, (ast.Tuple, ast.List)):
            for x in ast.walk(n):
                out[id(x)] = (n.target.id, _strings(n.iter.elts))
    return out


def conftest_stubs(text=None):
    """(module, name) every autouse fixture in tests/conftest.py replaces with monkeypatch.setattr. #1796."""
    if text is None:
        return _live_stubs()
    tree = ast.parse(text)
    top = _import_aliases(tree.body)
    out = set()
    for fn in tree.body:
        if not (isinstance(fn, ast.FunctionDef) and _is_autouse(fn)):
            continue
        aliases = {**top, **_import_aliases(n for n in ast.walk(fn) if isinstance(n, (ast.Import, ast.ImportFrom)))}
        loops = _loop_names(fn)
        for c in ast.walk(fn):
            if not (isinstance(c, ast.Call) and _call_name(c) == "setattr" and len(c.args) >= 2):
                continue
            owner = _dotted(c.args[0], aliases)
            name = c.args[1]
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                names = [name.value]
            elif isinstance(name, ast.Name) and loops.get(id(c), ("",))[0] == name.id:
                names = loops[id(c)][1]
            else:
                names = []
            out |= {(owner, n) for n in names} if owner else set()
    return out


_STUBS = []


def _live_stubs():
    if not _STUBS:
        _STUBS.append(frozenset(conftest_stubs(CONFTEST.read_text(encoding="utf-8"))))
    return _STUBS[0]


def _loading_stmts(body):
    for s in body:
        yield s
        if isinstance(s, (ast.If, ast.Try, ast.With, ast.ClassDef)):
            yield from _loading_stmts([x for x in ast.iter_child_nodes(s) if isinstance(x, ast.stmt)])


def stub_bindings(text, rel, stubs=None):
    """A name conftest stubs for every test, bound when the module loads: a from-import or a default argument. #1796."""
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    stubs = conftest_stubs() if stubs is None else stubs
    mod = _module_of(rel)
    aliases = _import_aliases(tree.body, mod, Path(rel).name == "__init__.py")
    found = set()
    for s in _loading_stmts(tree.body):
        if isinstance(s, ast.ImportFrom):
            for a in s.names:
                if tuple(_import_aliases([s], mod, Path(rel).name == "__init__.py")[a.asname or a.name]
                         .rsplit(".", 1)) in stubs:
                    found.add((s.lineno, f"imports {a.name} by name"))
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        for d in fn.args.defaults + [k for k in fn.args.kw_defaults if k is not None]:
            dotted = _dotted(d, aliases, mod)
            if dotted and tuple(dotted.rsplit(".", 1)) in stubs:
                found.add((d.lineno, f"binds {ast.unparse(d)} as a default"))
    return out + [f"{rel}:{line}: {why}, so conftest's stub of it never reaches this module"
                  for line, why in sorted(found)]


#: Process and PATH calls a test stubs or refuses; a default naming one keeps whatever was in force when the module loaded. #2563
LATE_BOUND = frozenset({("subprocess", n) for n in ("run", "check_output", "check_call", "call", "getoutput", "getstatusoutput")}
                       | {("shutil", "which")})


def early_bound_calls(text, rel, names=LATE_BOUND):
    """A default argument that names subprocess.run, shutil.which or the like: bound at import, so a stub then in force stays. #2563."""
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    mod = _module_of(rel)
    aliases = _import_aliases(tree.body, mod, Path(rel).name == "__init__.py")
    found = set()
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for d in fn.args.defaults + [k for k in fn.args.kw_defaults if k is not None]:
                dotted = _dotted(d, aliases, mod)
                if dotted and tuple(dotted.rsplit(".", 1)) in names:
                    found.add((d.lineno, ast.unparse(d)))
    return out + [f"{rel}:{line}: binds {what} as a default, so a stub or refusal in force at first import stays; "
                  "default to None and look it up when called" for line, what in sorted(found)]


#: The only modules that may download from the hub, and why each may; a candidate's weights only through fetching. #2015.
DOWNLOAD_SITES = {
    "harness/fetching.py": "the test's own fetch: a screen, measurement or confirmation fetches what it runs",
    "harness/gguf.py": "a GGUF for the router, for a test or an adopted model on a machine lacking it",
    "harness/ds4.py": "a ds4 GGUF a person fetches, or an adopted one served on a machine lacking it",
    "harness/checks/adherence.py": "the pinned HPSv2 scorer the image checks run",
    "harness/checks/staging.py": "the pinned OWLv2 detector the staging check runs",
    "harness/decider_score.py": "the pinned decider scorer",
    "harness/nimble_score.py": "the pinned nimble scorer",
    "harness/needle.py": "the pinned needle runner",
    "harness/llama_vlm.py": "the vision labeller a by-hand vision run loads, by revision",
    "harness/mlx_vlm_label.py": "config.json only, metadata",
    "harness/chaos.py": "fault scenarios in a scratch home",
    "evals/swebench.py": "a dataset, not weights",
    "scripts/fetch-h3-weights.sh": "a by-hand engine install",
    "scripts/setup-omnisvg.sh": "a by-hand engine install",
}
_DOWNLOADERS = {"snapshot_download", "hf_hub_download"}
_DOWNLOAD_CLI = re.compile(r"\b(?:hf|huggingface-cli)\s+download\b")


def hf_downloads(text, rel):
    """A hub download outside DOWNLOAD_SITES: a call, an import of one, or the hf download CLI in a string (#2015)."""
    if rel in DOWNLOAD_SITES:
        return []
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    lines = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and _call_name(n) in _DOWNLOADERS:
            lines.add(n.lineno)
        elif isinstance(n, ast.ImportFrom) and any(a.name in _DOWNLOADERS for a in n.names):
            lines.add(n.lineno)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and _DOWNLOAD_CLI.search(n.value):
            lines.add(n.lineno)
    return out + [f"{rel}:{line}: downloads from the hub outside the allowed sites; a candidate's weights come "
                  "only through harness.fetching, as its test starts" for line in sorted(lines)]


def hf_downloads_shell(text, rel):
    """The same, in a shell script: a python download call or the hf download CLI outside DOWNLOAD_SITES (#2015)."""
    if rel in DOWNLOAD_SITES:
        return []
    return [f"{rel}:{i}: downloads from the hub outside the allowed sites" for i, line in enumerate(text.splitlines(), 1)
            if not line.lstrip().startswith("#")
            and (_DOWNLOAD_CLI.search(line) or any(f"{d}(" in line or f"import {d}" in line for d in _DOWNLOADERS))]


_SESSION_SQL = (
    (re.compile(r"^\s*SET\s+(?:SESSION\s+)?(?:ROLE\b|AUTHORIZATION\b|(?!LOCAL\b|TRANSACTION\b|CONSTRAINTS\b)[\w.]+\s*(?:=|TO\b))"),
     "a plain SET lasts the session; use SET LOCAL"),
    (re.compile(r"\bset_config\s*\([^)]*,\s*(?:false|'f')\s*\)", re.I), "set_config(..., false) lasts the session; pass true"),
    (re.compile(r"^\s*(?:LISTEN|PREPARE)\b", re.I), "LISTEN and PREPARE last the session"),
    (re.compile(r"\bWITH\s+HOLD\b", re.I), "a WITH HOLD cursor outlives its transaction"),
    (re.compile(r"^\s*CREATE\s+(?:GLOBAL\s+|LOCAL\s+)?TEMP(?:ORARY)?\s+(?!.*ON\s+COMMIT\s+DROP)", re.I | re.S),
     "a temp table lasts the session; add ON COMMIT DROP"),
)
_SESSION_LOCK = re.compile(r"\bpg_(?:try_)?advisory_lock(?:_shared)?\s*\(", re.I)
_SESSION_ATTRS = {"autocommit", "read_only", "deferrable", "isolation_level"}
#: The function that puts a pooled connection's attributes back is the one place they are assigned.
SESSION_RESETTERS = {"harness/store.py": {"reset"}}


def _sql_text(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(p.value if isinstance(p, ast.Constant) else "{}" for p in node.values)
    return None


def _owner_text(tree):
    """Each string node -> every string in the function around it, so an advisory lock finds its unlock."""
    owner = {}
    for fn in [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        texts = " ".join(t for t in map(_sql_text, ast.walk(fn)) if t)
        for n in ast.walk(fn):
            if _sql_text(n) is not None:
                owner[id(n)] = texts
    return owner


def session_state(text, rel):
    """Harness code that changes a Postgres session outside SET LOCAL or a transaction: the next pooled borrower inherits it (#2212)."""
    if not rel.startswith("harness/"):
        return []
    tree, out = _parse(text, rel)
    if tree is None:
        return out
    owner, found = _owner_text(tree), set()
    skip = {id(c) for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name in SESSION_RESETTERS.get(rel, ())
            for c in ast.walk(f)}
    skip |= {id(p) for j in ast.walk(tree) if isinstance(j, ast.JoinedStr) for p in j.values}
    for n in ast.walk(tree):
        if id(n) in skip:
            continue
        sql = _sql_text(n)
        if sql is not None:
            for rx, why in _SESSION_SQL:
                if rx.search(sql):
                    found.add((n.lineno, why))
            if _SESSION_LOCK.search(sql) and "advisory_unlock" not in owner[id(n)]:
                found.add((n.lineno, "a session advisory lock with no unlock in the same function; use pg_advisory_xact_lock"))
        elif isinstance(n, (ast.Assign, ast.AugAssign)):
            for t in n.targets if isinstance(n, ast.Assign) else [n.target]:
                if isinstance(t, ast.Attribute) and t.attr in _SESSION_ATTRS:
                    found.add((n.lineno, f"assigning .{t.attr} changes the connection for its next borrower"))
    return out + [f"{rel}:{line}: {why}" for line, why in sorted(found)]
