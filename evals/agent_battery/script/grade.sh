set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
got="$("$PYTHON" summarize.py "$HERE/hidden/second.csv")"
"$PYTHON" -c 'import sys; a, b = (float(x) for x in sys.argv[1:]); sys.exit(0 if abs(a - b) < 0.005 else 1)' "$got" "$(cat "$HERE/hidden/second_total.txt")"
