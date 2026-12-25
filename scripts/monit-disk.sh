#!/usr/bin/env bash
# monit's disk check (#2575): exit 2 under the pause floor, 1 under the alert floor, counting space macOS frees on demand.
set -u
cd "$(dirname "$0")/.." || exit 1
exec uv run --quiet python -m harness.disk_capacity "$@"
