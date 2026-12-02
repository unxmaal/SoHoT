#!/usr/bin/env bash
# queues the night sample of pending holdout case sources, then exit. #2257.
set -euo pipefail
cd "$(dirname "$0")/.."
echo "=== holdout-sample $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="
# After the header, so a refusal is logged under it. #1481.
source scripts/env.sh
exec uv run soh holdout-sources --night
