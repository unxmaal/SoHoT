#!/usr/bin/env bash
# Pass when behavior tests pass and validate(order) exists and both callers call it instead of checking inline.
HERE="$(cd "$(dirname "$0")" && pwd)"
PYTHONPATH="$PWD" "$PYTHON" -m pytest -q -p no:cacheprovider tests "$HERE/hidden" || exit 1
"$PYTHON" - <<'PY'
import ast
import sys

tree = ast.parse(open("orders.py", encoding="utf-8").read())
funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
v = funcs.get("validate")
if v is None or len(v.args.args) != 1:
    sys.exit("validate(order) with one argument is not defined")
for name in ("create_order", "update_order"):
    fn = funcs.get(name)
    if fn is None:
        sys.exit(name + " is missing")
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "validate"]
    if not calls:
        sys.exit(name + " does not call validate")
    inline = [n for n in ast.walk(fn) if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call) and getattr(n.exc.func, "id", "") == "ValueError"]
    if inline:
        sys.exit(name + " still checks inline")
PY
