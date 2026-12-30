#!/usr/bin/env bash
# Pass when config.toml parses and equals the expected file, type included.
HERE="$(cd "$(dirname "$0")" && pwd)"
"$PYTHON" - "$HERE/hidden/expected.toml" <<'PY'
import json
import sys
import tomllib

with open("config.toml", "rb") as f:
    got = tomllib.load(f)
with open(sys.argv[1], "rb") as f:
    want = tomllib.load(f)
# json text tells 8 from 8.0 and True
if json.dumps(got, sort_keys=True) != json.dumps(want, sort_keys=True):
    print("config.toml differs from the expected settings")
    sys.exit(1)
PY
