#!/usr/bin/env bash
# Run ON the probe machine: installs the serving probe as a user LaunchAgent that calls every lane through the serving machine's MCP every 5 minutes. #2320.
# It first proves one call reaches the URL from a launchd job (the context macOS Local Network privacy judges), and installs nothing if it does not. #2338.
# usage: scripts/serving-probe-install.sh http://<serving-host>.local:8899/mcp
set -euo pipefail
URL="${1:?usage: serving-probe-install.sh <mcp url>}"
DIR="$HOME/.serving-probe"
LABEL="com.unxmaal.serving-probe"
CHECK_LABEL="$LABEL.check"
AGENTS="$HOME/Library/LaunchAgents"
PLIST="$AGENTS/$LABEL.plist"
CHECK_PLIST="$DIR/$CHECK_LABEL.plist"
PY="${SERVING_PROBE_PYTHON:-/usr/bin/python3}"
GUI="gui/$(id -u)"
mkdir -p "$DIR" "$AGENTS"
cp "$(dirname "$0")/../harness/serving_probe.py" "$DIR/serving_probe.py"

agent() { # label out-file then the program and its arguments
  local label="$1" out="$2" tail="$3" args="" a; shift 3
  for a in "$PY" -I "$DIR/serving_probe.py" "$@"; do args="$args<string>$a</string>"; done
  cat <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$label</string>
<key>ProgramArguments</key><array>$args</array>
$tail
<key>StandardOutPath</key><string>$out</string>
<key>StandardErrorPath</key><string>$out</string>
</dict></plist>
PL
}
unload() { if launchctl print "$GUI/$1" >/dev/null 2>&1; then launchctl bootout "$GUI/$1"; fi; }

unload "$CHECK_LABEL"
rm -f "$DIR/check.log"
agent "$CHECK_LABEL" "$DIR/check.log" "<key>RunAtLoad</key><true/>" check --url "$URL" > "$CHECK_PLIST"
launchctl bootstrap "$GUI" "$CHECK_PLIST"
for _ in $(seq 1 60); do [ -s "$DIR/check.log" ] && break; sleep 1; done
unload "$CHECK_LABEL"
rm -f "$CHECK_PLIST"
if ! grep -q '^reached ' "$DIR/check.log" 2>/dev/null; then
  echo "not installed: one call to $URL from a launchd job did not get through: $(cat "$DIR/check.log" 2>/dev/null || echo 'no answer in 60s')" >&2
  exit 1
fi
echo "$(cat "$DIR/check.log")"

agent "$LABEL" "$DIR/last.log" "<key>StartInterval</key><integer>300</integer><key>RunAtLoad</key><true/>" run --url "$URL" > "$PLIST"
unload "$LABEL"
launchctl bootstrap "$GUI" "$PLIST"
echo "installed $LABEL; rows in $DIR/rows.jsonl, last pass in $DIR/last.log"
