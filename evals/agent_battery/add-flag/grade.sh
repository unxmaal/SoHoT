#!/usr/bin/env bash
# Run from the work copy; PYTHON names the interpreter.
HERE="$(cd "$(dirname "$0")" && pwd)"
export PYTHONDONTWRITEBYTECODE=1
PYTHONPATH="$PWD" "$PYTHON" -m pytest -q -p no:cacheprovider tests "$HERE/hidden"
