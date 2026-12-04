#!/usr/bin/env bash
# monit's MCP check (#2313): exit 1 when an MCP initialize on the server's port does not answer in time.
set -u
cd "$(dirname "$0")/.." || exit 1
exec uv run --quiet python -m harness.status_probe mcp
