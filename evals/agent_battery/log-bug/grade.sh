#!/usr/bin/env bash
# Pass when the input from crash.log parses and the fixture and hidden tests pass.
HERE="$(cd "$(dirname "$0")" && pwd)"
PYTHONPATH="$PWD" "$PYTHON" -m pytest -q -p no:cacheprovider tests "$HERE/hidden"
