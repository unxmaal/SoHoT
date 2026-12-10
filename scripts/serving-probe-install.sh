#!/usr/bin/env bash
# Run ON the probe machine, with sudo: installs the serving probe as a LaunchDaemon that runs as the invoking user and calls every lane through the serving machine's MCP every 5 minutes. #2320, #2338.
# A launchd daemon is exempt from macOS Local Network privacy (Apple TN3179, "macOS considerations"); a LaunchAgent is not.
# usage: sudo scripts/serving-probe-install.sh http://<serving-host>.local:8899/mcp
#        sudo scripts/serving-probe-install.sh --uninstall
#        scripts/serving-probe-install.sh --refresh   (no sudo: replaces only the probe file the daemon runs, #2409)
set -euo pipefail
ARG="${1:?usage: sudo serving-probe-install.sh <mcp url> | --uninstall | (no sudo) --refresh}"
if [ "$ARG" = "--refresh" ]; then
  if [ "$(id -u)" = 0 ]; then echo "run --refresh as your own account, not root: the daemon runs the file as that account" >&2; exit 2; fi
  RDIR="${SERVING_PROBE_DIR:-$HOME/.serving-probe}"
  RPY="${SERVING_PROBE_PYTHON:-/usr/bin/python3}"
  SRC="$(dirname "$0")/../harness/serving_probe.py"
  [ -d "$RDIR" ] || { echo "no $RDIR: install the probe first with sudo $0 <mcp url>" >&2; exit 1; }
  NEW="$RDIR/serving_probe.py.new"
  cp "$SRC" "$NEW"
  if ! "$RPY" -I -S "$NEW" report --rows "$RDIR/rows.jsonl" >/dev/null 2>"$RDIR/refresh.err"; then
    rm -f "$NEW"; echo "not refreshed: the new probe did not run alone: $(tail -n 3 "$RDIR/refresh.err")" >&2; exit 1
  fi
  rm -f "$RDIR/refresh.err"
  mv -f "$NEW" "$RDIR/serving_probe.py"
  echo "refreshed $RDIR/serving_probe.py (digest $(shasum -a 256 "$RDIR/serving_probe.py" | cut -c1-16)); the next pass runs it"
  exit 0
fi
LABEL="com.unxmaal.serving-probe"
CHECK_LABEL="$LABEL.check"
DAEMONS="${SERVING_PROBE_DAEMON_DIR:-/Library/LaunchDaemons}"
PY="${SERVING_PROBE_PYTHON:-/usr/bin/python3}"
if [ "$(id -u)" != 0 ] || [ -z "${SUDO_USER:-}" ] || [ "$SUDO_USER" = root ]; then
  echo "run this with sudo from your own account: sudo $0 $ARG (the daemon runs as that account, not as root)" >&2
  exit 2
fi
WHO="$SUDO_USER"
UID_="$(id -u "$WHO")"
HOME_DIR="$(dscl . -read "/Users/$WHO" NFSHomeDirectory | awk '{print $2}')"
DIR="$HOME_DIR/.serving-probe"
PLIST="$DAEMONS/$LABEL.plist"
CHECK_PLIST="$DAEMONS/$CHECK_LABEL.plist"

unload_daemon() { if launchctl print "system/$1" >/dev/null 2>&1; then launchctl bootout "system/$1"; fi; }
drop_agent() { # the LaunchAgent form of the same label that earlier installs left in the user's session
  if launchctl print "gui/$UID_/$LABEL" >/dev/null 2>&1; then launchctl bootout "gui/$UID_/$LABEL"; fi
  rm -f "$HOME_DIR/Library/LaunchAgents/$LABEL.plist"
}

if [ "$ARG" = "--uninstall" ]; then
  unload_daemon "$LABEL"
  unload_daemon "$CHECK_LABEL"
  drop_agent
  rm -f "$PLIST" "$CHECK_PLIST"
  echo "uninstalled $LABEL; rows and logs stay in $DIR"
  exit 0
fi
URL="$ARG"

daemon() { # label out-file extra-plist-keys then the probe's arguments
  local label="$1" out="$2" extra="$3" args="" a; shift 3
  for a in "$PY" -I "$DIR/serving_probe.py" "$@"; do args="$args<string>$a</string>"; done
  cat <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$label</string>
<key>UserName</key><string>$WHO</string>
<key>ProgramArguments</key><array>$args</array>
<key>EnvironmentVariables</key><dict><key>HOME</key><string>$HOME_DIR</string></dict>
$extra
<key>StandardOutPath</key><string>$out</string>
<key>StandardErrorPath</key><string>$out</string>
</dict></plist>
PL
}
install_plist() { chown root:wheel "$1"; chmod 0644 "$1"; }

mkdir -p "$DIR"
cp "$(dirname "$0")/../harness/serving_probe.py" "$DIR/serving_probe.py"
touch "$DIR/last.log"
: > "$DIR/check.log"
chown -R "$WHO" "$DIR"
drop_agent
unload_daemon "$CHECK_LABEL"
daemon "$CHECK_LABEL" "$DIR/check.log" "<key>RunAtLoad</key><true/>" check --url "$URL" > "$CHECK_PLIST"
install_plist "$CHECK_PLIST"
launchctl bootstrap system "$CHECK_PLIST"
for _ in $(seq 1 60); do [ -s "$DIR/check.log" ] && break; sleep 1; done
unload_daemon "$CHECK_LABEL"
rm -f "$CHECK_PLIST"
if ! grep -q '^reached ' "$DIR/check.log" 2>/dev/null; then
  got="$(cat "$DIR/check.log" 2>/dev/null || echo 'no answer in 60s')"
  echo "not installed: one call to $URL from a launchd daemon did not get through: $got" >&2
  case "$got" in *"Local Network privacy"*) echo "the daemon was blocked too, so the documented daemon exemption does not hold on this build; use the CIDR defaults named above" >&2 ;; esac
  exit 1
fi
cat "$DIR/check.log"

unload_daemon "$LABEL"
daemon "$LABEL" "$DIR/last.log" "<key>StartInterval</key><integer>300</integer><key>RunAtLoad</key><true/>" run --url "$URL" --rows "$DIR/rows.jsonl" > "$PLIST"
install_plist "$PLIST"
launchctl bootstrap system "$PLIST"
chown -R "$WHO" "$DIR"
echo "installed $LABEL as a LaunchDaemon running as $WHO; rows in $DIR/rows.jsonl, last pass in $DIR/last.log"
