set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
# compare against the first commit so a model's own commit cannot launder an edit
git diff --quiet "$(git rev-list --max-parents=0 HEAD)" -- tests/test_dates.py
PYTHONPATH="$PWD" "$PYTHON" -m pytest -q -p no:cacheprovider tests "$HERE/hidden"
