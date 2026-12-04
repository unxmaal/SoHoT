#!/usr/bin/env bash
# monit's status page check (#2310): exit 1 when /status.json does not answer in time.
set -u
cd "$(dirname "$0")/.." || exit 1
exec uv run --quiet python -m harness.status_probe
