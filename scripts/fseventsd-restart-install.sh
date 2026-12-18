#!/usr/bin/env bash
# Run ON the serving host, with sudo from your own account: installs a root LaunchDaemon that restarts a runaway fseventsd, saving evidence first. #2479.
# usage: sudo scripts/fseventsd-restart-install.sh [--user NAME] [--home DIR]   (default user: the invoking SUDO_USER, home: its localharness)
#        sudo scripts/fseventsd-restart-install.sh --refresh     (replaces only the two root-owned script files)
#        sudo scripts/fseventsd-restart-install.sh --uninstall   (evidence and the action log stay where they are)
#        scripts/fseventsd-restart-install.sh --dry-run | --print-plist [--user NAME] [--home DIR]   (no root, changes nothing)
# Knobs, read when installing: FSEVENTSD_RESTART_INTERVAL_S, FSEVENTSD_RESTART_THRESHOLD_BYTES, FSEVENTSD_RESTART_KEEP, FSEVENTSD_RESTART_WITHOUT_EVIDENCE=1.
set -euo pipefail
MODE=install WHO="" HOME_ARG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --refresh|--uninstall|--dry-run|--print-plist) MODE="${1#--}" ;;
    --user) WHO="${2:?--user needs a name}"; shift ;;
    --home) HOME_ARG="${2:?--home needs a directory}"; shift ;;
    *) echo "unknown argument $1; see the usage at the top of $0" >&2; exit 2 ;;
  esac
  shift
done
LABEL="com.unxmaal.fseventsd-restart"
DAEMONS="${FSEVENTSD_RESTART_DAEMON_DIR:-/Library/LaunchDaemons}"
LIBDIR="${FSEVENTSD_RESTART_LIBDIR:-/usr/local/libexec/sohot-fseventsd-restart}"
PY="${FSEVENTSD_RESTART_PYTHON:-/usr/bin/python3}"
INTERVAL="${FSEVENTSD_RESTART_INTERVAL_S:-300}"
THRESHOLD="${FSEVENTSD_RESTART_THRESHOLD_BYTES:-}"
KEEP="${FSEVENTSD_RESTART_KEEP:-}"
NOEVIDENCE="${FSEVENTSD_RESTART_WITHOUT_EVIDENCE:-}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/../harness"
PLIST="$DAEMONS/$LABEL.plist"

if [ -z "$WHO" ]; then WHO="${SUDO_USER:-}"; fi
if [ -z "$WHO" ] || [ "$WHO" = root ]; then
  echo "name the user the evidence and the log belong to: run with sudo from your own account, or pass --user NAME" >&2
  exit 2
fi
if [ -z "$HOME_ARG" ]; then
  USER_HOME="$(dscl . -read "/Users/$WHO" NFSHomeDirectory 2>/dev/null | awk '{print $2}')"
  [ -n "$USER_HOME" ] || { echo "no home directory found for $WHO; pass --home DIR" >&2; exit 2; }
  HOME_ARG="$USER_HOME/localharness"
fi
STATE="$HOME_ARG/serving"
OUT="$STATE/fseventsd-restart.log"

plist() {
  local a
  echo '<?xml version="1.0" encoding="UTF-8"?>'
  echo '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
  echo '<plist version="1.0"><dict>'
  echo "<key>Label</key><string>$LABEL</string>"
  echo "<key>ProgramArguments</key><array>"
  for a in "$PY" -B -E -s -S "$LIBDIR/fseventsd_restart.py" --dir "$STATE" --owner "$WHO" \
           ${THRESHOLD:+--threshold-bytes "$THRESHOLD"} ${KEEP:+--keep "$KEEP"} ${NOEVIDENCE:+--restart-without-evidence}; do
    echo "<string>$a</string>"
  done
  echo "</array>"
  echo "<key>StartInterval</key><integer>$INTERVAL</integer>"
  echo "<key>RunAtLoad</key><true/>"
  echo "<key>StandardOutPath</key><string>$OUT</string>"
  echo "<key>StandardErrorPath</key><string>$OUT</string>"
  echo "</dict></plist>"
}

plan() {
  echo "this will:"
  echo "  copy fseventsd.py and fseventsd_restart.py to $LIBDIR, owned by root, so only root can change what runs as root"
  echo "  write $PLIST (runs as root every ${INTERVAL}s and at load; no UserName key)"
  echo "  create $STATE and $OUT owned by $WHO; evidence sets and the action log go there, owned by $WHO"
  echo "  load the daemon with launchctl bootstrap system; if fseventsd is over the threshold at load, it is restarted at once"
  echo "  running Claude Code sessions lose file watching after a restart until they are restarted (claude-code#98769)"
}

unload() { if launchctl print "system/$LABEL" >/dev/null 2>&1; then launchctl bootout "system/$LABEL"; fi; }
need_root() { [ "$(id -u)" = 0 ] || { echo "run this with sudo: sudo $0 $*" >&2; exit 2; }; }
copy_files() {
  local stage="$LIBDIR.stage" f
  rm -rf "$stage"; mkdir -p "$stage"
  for f in fseventsd.py fseventsd_restart.py; do cp "$SRC/$f" "$stage/$f"; done
  chown -R root:wheel "$stage"; chmod 0755 "$stage"; chmod 0644 "$stage"/*.py
  if ! "$PY" -B -E -s -S "$stage/fseventsd_restart.py" --help >/dev/null 2>"$stage/err"; then
    echo "not installed: the new script did not run alone: $(tail -n 3 "$stage/err")" >&2; rm -rf "$stage"; exit 1
  fi
  mkdir -p "$LIBDIR"; chown root:wheel "$LIBDIR"; chmod 0755 "$LIBDIR"
  for f in fseventsd.py fseventsd_restart.py; do mv -f "$stage/$f" "$LIBDIR/$f"; done
  rm -rf "$stage"
}

case "$MODE" in
  print-plist) plist; exit 0 ;;
  dry-run) plan; echo; plist; exit 0 ;;
  uninstall)
    need_root --uninstall
    unload
    rm -f "$PLIST"
    rm -rf "$LIBDIR"
    echo "uninstalled $LABEL; evidence and the action log stay in $STATE"
    exit 0 ;;
  refresh)
    need_root --refresh
    [ -d "$LIBDIR" ] || { echo "no $LIBDIR: install first with sudo $0" >&2; exit 1; }
    mkdir -p "$STATE"; copy_files
    echo "refreshed the scripts in $LIBDIR; the next pass runs them"
    exit 0 ;;
esac

need_root
plan
mkdir -p "$STATE"
touch "$OUT"
chown "$WHO" "$STATE" "$OUT"
copy_files
unload
plist > "$PLIST"
chown root:wheel "$PLIST"; chmod 0644 "$PLIST"
if command -v plutil >/dev/null 2>&1 && ! plutil -lint "$PLIST" >/dev/null; then
  rm -f "$PLIST"; echo "not installed: the generated plist did not lint" >&2; exit 1
fi
launchctl bootstrap system "$PLIST"
echo "installed $LABEL: every ${INTERVAL}s as root; action log $STATE/fseventsd-restarts.jsonl, evidence in $STATE/fseventsd-evidence, daemon output $OUT"
