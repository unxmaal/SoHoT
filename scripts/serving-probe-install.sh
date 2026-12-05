#!/usr/bin/env bash
# Run ON the probe machine: installs the serving probe as a user LaunchAgent that calls every lane through the serving machine's MCP every 5 minutes. #2320.
# usage: scripts/serving-probe-install.sh http://<serving-host>.local:8899/mcp
set -euo pipefail
URL="${1:?usage: serving-probe-install.sh <mcp url>}"
DIR="$HOME/.serving-probe"
LABEL="com.unxmaal.serving-probe"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
mkdir -p "$DIR" "$HOME/Library/LaunchAgents"
cp "$(dirname "$0")/../harness/serving_probe.py" "$DIR/serving_probe.py"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$LABEL</string>
<key>ProgramArguments</key><array><string>/usr/bin/python3</string><string>-I</string><string>$DIR/serving_probe.py</string><string>run</string><string>--url</string><string>$URL</string></array>
<key>StartInterval</key><integer>300</integer>
<key>RunAtLoad</key><true/>
<key>StandardOutPath</key><string>$DIR/last.log</string>
<key>StandardErrorPath</key><string>$DIR/last.log</string>
</dict></plist>
PL
if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then launchctl bootout "gui/$(id -u)/$LABEL"; fi
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "installed $LABEL; rows in $DIR/rows.jsonl, last pass in $DIR/last.log"
