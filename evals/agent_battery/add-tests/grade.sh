#!/usr/bin/env bash
# Pass when the model's tests pass on the original durations.py and fail on each hidden mutant.
HERE="$(cd "$(dirname "$0")" && pwd)"
export PYTHONDONTWRITEBYTECODE=1
restore() { git show "$(git rev-list --max-parents=0 HEAD)":durations.py > durations.py; }
run_tests() { PYTHONPATH="$PWD" "$PYTHON" -m pytest -q -p no:cacheprovider tests; }
restore
run_tests || { echo "tests fail on the original durations.py"; exit 1; }
for m in m1 m2 m3; do
    cp "$HERE/hidden/mutants/$m.py" durations.py
    if run_tests >/dev/null 2>&1; then
        restore
        echo "tests do not catch mutant $m"
        exit 1
    fi
done
restore
