#!/usr/bin/env bash
# launchd units for the three services, so the machine comes back up serving
# after a reboot or a crash without anyone remembering three script names.
#
#   ./scripts/launchd.sh generate [DIR]   write the plists (default: $LH_HOME/launchd)
#   ./scripts/launchd.sh install          write them to ~/Library/LaunchAgents and load
#   ./scripts/launchd.sh uninstall        unload and remove them
#   ./scripts/launchd.sh status           what launchd thinks is running
#
# Generated from one loop rather than three hand-written files. The last time
# this repo had three near-identical things the copies disagreed about which
# port they used, and that took a while to find.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
# What this run parsed; deploy can rewrite the file under it. #821.
SELF_SUM="$(cksum < "$0")"
AGENTS="$HOME/Library/LaunchAgents"
# One place for everything this project produces; see harness/paths.py.
LH_HOME="${LOCALHARNESS_HOME:-$HOME/localharness}"
LH_LOGS="$LH_HOME/logs"
PREFIX="com.unxmaal.localharness"
# What a manual install read from the owner's shell, so a launchd reinstall renders the same units. #1518.
INSTALL_ENV="$LH_HOME/install.env"
RECORDED="LH_EVAL_SPLIT LH_EVAL_HOME HF_HOME HF_MIN_FREE_GB PATH LH_WATCHDOG_ACT LH_WATCHDOG_FILE LH_REVIEW_FILE DISCOVER_HOURS AUDIT_HOURS WATCHDOG_EVERY_MIN ENERGY_EVERY_MIN DELEGATIONS_EVERY_MIN DEPLOY_EVERY_MIN LEDGER_HOURS MORNING_HOURS MORNING_MINUTE CLAUDE_NEWS_WEEKDAY CLAUDE_NEWS_HOUR REVIEW_WEEKDAY REVIEW_HOUR SWEEP_CHECK_HOURS"

# One variable's recorded value; rc 1 when the record does not hold it.
_recorded() {
  local line
  [ -f "$INSTALL_ENV" ] || return 1
  line="$(grep -m1 "^$1=" "$INSTALL_ENV")" || return 1
  printf '%s' "${line#*=}"
}

# reinstall takes the record and nothing from its caller; install takes its caller, else the last record.
_install_env() {
  local var val
  case "$1" in
    reinstall)
      if [ ! -f "$INSTALL_ENV" ]; then
        echo "FATAL: no recorded install environment at $INSTALL_ENV, so reinstall would render units from" >&2
        echo "       launchd's empty environment. Run ./scripts/launchd.sh install once from the owner's shell." >&2
        exit 1
      fi
      for var in $RECORDED; do
        if val="$(_recorded "$var")" && [ -n "$val" ]; then
          export "$var=$val"
        elif [ "$var" = PATH ]; then
          export PATH="/usr/bin:/bin:/usr/sbin:/sbin"
        else
          unset "$var"
        fi
      done
      unset HF_ROOT
      if [ -z "${HF_HOME:-}" ] || ! ls "$HF_HOME" >/dev/null 2>&1; then
        echo "FATAL: the weights location recorded in $INSTALL_ENV (HF_HOME=${HF_HOME:-nothing}) cannot be read." >&2
        echo "       reinstall will not fall back to another location; attach the volume, or run install again." >&2
        exit 1
      fi ;;
    install)
      for var in $RECORDED; do
        [ -n "${!var:-}" ] && continue
        [ "$var" = HF_HOME ] && [ -n "${HF_ROOT:-}" ] && continue
        val="$(_recorded "$var")" || val=""
        if [ -z "$val" ] && [ -f "$LH_HOME/$var" ]; then val="$(tr -d '[:space:]' < "$LH_HOME/$var")"; fi
        if [ -n "$val" ]; then export "$var=$val"; fi
      done
      for var in $RECORDED; do
        if [ -n "${!var:-}" ]; then GIVEN="$GIVEN $var"; fi
      done ;;
    # The probe asks about the weights reinstall will render, once an install recorded them. #1516.
    probe) if [ -f "$INSTALL_ENV" ]; then _install_env reinstall; fi ;;
  esac
  return 0
}
# What install was given, before the defaults below fill the rest: only these are recorded.
GIVEN=""
_install_env "${1:-}"

# Write the record from what this install resolved; HF_HOME is env.sh's answer, as the units get it.
_record_install_env() {
  local var val tmp="$INSTALL_ENV.$$"
  mkdir -p "$LH_HOME"
  {
    echo "# Written by scripts/launchd.sh install; reinstall and the deploy switch read it (#1518)."
    printf 'HF_HOME=%s\n' "$(_hf_root)"
    for var in $GIVEN; do
      [ "$var" = HF_HOME ] && continue
      val="${!var:-}"
      if [ -n "$val" ]; then printf '%s=%s\n' "$var" "$val"; fi
    done
  } > "$tmp"
  mv "$tmp" "$INSTALL_ENV"
  echo "recorded the install environment in $INSTALL_ENV"
}
# The agents run DEPLOY, a worktree that only ever holds origin/main, so branch
# work in the checkout this script lives in never becomes production. #290.
SRC="${LH_REPO:-$REPO}"
DEPLOY="${LH_DEPLOY:-$LH_HOME/deploy}"
# `discover` is not a server. It is the scheduled sweep, and it is in this
# list because the thing that must survive a reboot is the SCHEDULE. #261.
SERVICES="interactive gateway mlx eval tts mcp discover worker audit ds4 watchdog energy ledger morning claude-news otel sweep-check delegations review holdout-sample deploy"

#: Services that RUN AND EXIT rather than serve, at fixed local hours. KeepAlive
#: would rerun a finished sweep at once; StartInterval counts from load, so a day
#: of installs never lets it fire (#625). harness/heartbeat reads the installed hours (#705).
declare -a PERIODIC=(discover audit watchdog energy ledger morning claude-news sweep-check delegations review holdout-sample deploy)
# Units an older install loaded that no release runs any more; install boots each out. The day fetch: a test fetches what it runs (#2015).
declare -a RETIRED=(fetch canary)
DISCOVER_HOURS="${DISCOVER_HOURS:-21}"
AUDIT_HOURS="${AUDIT_HOURS:-3}"                   # nightly, #492
# Seconds an install lets its units settle, and audit-units waits for a crashed one to come back, before failing it. #2539.
AUDIT_SETTLE_S="${LH_AUDIT_SETTLE_S:-15}"
# The watchdog watches this machine's own jobs, so every role runs it. #814.
WATCHDOG_EVERY_MIN="${WATCHDOG_EVERY_MIN:-5}"
# This machine's power through macmon, one reading a minute; every role samples its own. #826.
ENERGY_EVERY_MIN="${ENERGY_EVERY_MIN:-1}"
# Delegation outcomes inferred from the callers' transcripts, or expired to unknown, every N minutes. #1158.
DELEGATIONS_EVERY_MIN="${DELEGATIONS_EVERY_MIN:-60}"
# A green origin/main commit becomes a deploy job within N minutes; an idle poll is one git fetch, no gh call. #1506, #1684.
DEPLOY_EVERY_MIN="${DEPLOY_EVERY_MIN:-1}"
# How long install waits for a deferred periodic run to end before leaving it on the old unit. #1058.
DEFER_WAIT_S="${LH_DEFER_WAIT_S:-120}"
# The day's ledger row, written late each evening and rewritten the next. #826.
LEDGER_HOURS="${LEDGER_HOURS:-23}"
# The morning report, before the owner's day starts; it notifies only when something needs a person. #867.
MORNING_HOURS="${MORNING_HOURS:-6}"
MORNING_MINUTE="${MORNING_MINUTE:-30}"
# Claude Code changelog digest, weekly: launchd Weekday 1 is Monday. #866.
CLAUDE_NEWS_WEEKDAY="${CLAUDE_NEWS_WEEKDAY:-1}"
CLAUDE_NEWS_HOUR="${CLAUDE_NEWS_HOUR:-9}"
# The adversarial review, weekly on Sunday after the night's sweep; plan tokens, no GPU; it waits for a sweep still running. #1149.
REVIEW_WEEKDAY="${REVIEW_WEEKDAY:-0}"
REVIEW_HOUR="${REVIEW_HOUR:-4}"
# Tonight's sweep checked from launchd state and its heartbeat, an hour after it starts and hourly to 06:00. #1062.
SWEEP_CHECK_HOURS="${SWEEP_CHECK_HOURS:-22 23 0 1 2 3 4 5 6}"
# queues the night sample of pending holdout case sources, at these local hours. #2257.
HOLDOUT_SAMPLE_HOURS="${HOLDOUT_SAMPLE_HOURS:-2}"
# Periodic jobs that read or write the shared store: only the scheduler runs them. #703.
declare -a SCHEDULER_ONLY=(discover audit ledger morning claude-news sweep-check delegations review holdout-sample)
# Machines sharing one store run the periodic jobs on one of them: scheduler, or node for the rest. #703.
# An interactive node runs only the interactive server, for lanes the scheduler's gateway sends it first. #1562.
# A role given once is kept in $LH_HOME/role, so a later plain `make install` keeps it.
ROLE_FILE="$LH_HOME/role"
ROLE_GIVEN="${LH_ROLE:-}"
if [ -z "$ROLE_GIVEN" ] && [ -f "$ROLE_FILE" ]; then
  LH_ROLE="$(tr -d '[:space:]' < "$ROLE_FILE")"
fi
LH_ROLE="${LH_ROLE:-scheduler}"
case "$LH_ROLE" in
  scheduler|node|interactive|serving) ;;
  *) echo "LH_ROLE must be scheduler, node, interactive or serving, not '$LH_ROLE' (from ${ROLE_GIVEN:+the environment}${ROLE_GIVEN:-$ROLE_FILE})" >&2; exit 2 ;;
esac
# The serving role: its own home, labels and release link, beside the eval home. #2322, #2416.
SERVING_UNITS="gateway interactive mcp tts watchdog"
# The units the eval home gives up once serving has them: both homes keep a watchdog. #2532.
SERVING_HANDED_OVER="gateway interactive mcp tts"
# Eval units run at background priority once the serving role is split off; LH_EVAL_SPLIT=1 says it is. #2416.
EVAL_UNITS="worker eval mlx discover"
EVAL_HOME="${LH_EVAL_HOME:-}"
# The eval home's labels, which the serving prefix leaves alone; dry-run names the copies its install retires. #2532.
EVAL_PREFIX="$PREFIX"
#: Machine-level, shared by both homes on purpose: the gpu lease, generation.lock, the gateway key (one Keychain item, so no client changes).
SHARED_MACHINE="gpu-lease generation.lock gateway-key"
if [ "$LH_ROLE" = serving ]; then
  if [ -z "$EVAL_HOME" ]; then
    echo "LH_ROLE=serving needs LH_EVAL_HOME, the eval home beside it; it names no home by default" >&2
    exit 2
  fi
  if [ "$LH_HOME" = "$EVAL_HOME" ]; then
    echo "LH_ROLE=serving needs its own LOCALHARNESS_HOME, not the eval home $EVAL_HOME: it would replace that home's role file" >&2
    exit 2
  fi
  # Labels name the home, so both homes' units live side by side; the dash keeps them clear of volume.PREFIX's dotted match.
  PREFIX="$PREFIX-serving"
  ROLE_ENV="    <key>LOCALHARNESS_HOME</key><string>$LH_HOME</string>"$'\n'"    <key>LH_EVAL_HOME</key><string>$EVAL_HOME</string>"$'\n'"    <key>LH_SHARED_MACHINE</key><string>$SHARED_MACHINE</string>"$'\n'
  # Its own soh and lh, so the units run this home's release and the owner's PATH shims stay on the eval home's.
  export LH_SHIM_BIN="$LH_HOME/bin"
  JOB_PATH_HEAD="$LH_HOME/bin"
else
  ROLE_ENV=""
  JOB_PATH_HEAD="$HOME/.local/bin"
fi
if [ -n "$ROLE_GIVEN" ] && [ "${1:-}" != dry-run ]; then
  mkdir -p "$LH_HOME"
  printf '%s\n' "$LH_ROLE" > "$ROLE_FILE"
fi

# The services this machine runs: a node leaves the periodic ones to the scheduler.
units() {
  local service p skip
  for service in $SERVICES; do
    skip=""
    if [ "$LH_ROLE" = node ]; then
      for p in "${SCHEDULER_ONLY[@]}"; do [ "$p" = "$service" ] && skip=1; done
    fi
    [ "$LH_ROLE" = interactive ] && [ "$service" != interactive ] && skip=1
    [ "$LH_ROLE" = scheduler ] && [ "${LH_EVAL_SPLIT:-}" = 1 ] && [[ " $SERVING_HANDED_OVER " == *" $service "* ]] && skip=1
    if [ "$LH_ROLE" = serving ]; then
      case " $SERVING_UNITS " in *" $service "*) ;; *) skip=1 ;; esac
    fi
    [ -z "$skip" ] && printf '%s\n' "$service"
  done
  return 0
}

# launchd starts jobs with PATH=/usr/bin:/bin:/usr/sbin:/sbin and NOTHING else.
# uv, ffmpeg, rsvg-convert and rec all live in /opt/homebrew/bin, so without
# this every service dies on "command not found" -- the same trap a GUI-spawned
# wezterm set for the voice scripts, and it is just as invisible here.
# $HOME/.local/bin is where scripts/path-shim.sh puts `soh`, and serve-mcp.sh shells out to it for
# every tool call. Without it that unit loads, listens, and fails each call with
# "soh: command not found".
JOB_PATH="$JOB_PATH_HEAD:/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# AND PATH IS NOT THE ONLY THING launchd DROPS. env.sh resolves the weights
# cache from HF_ROOT, then an inherited HF_HOME, then ./hf_root in the checkout
# (RULE #222: a default naming one person's volume is not a default). A launchd
# job inherits neither variable, so it took the in-tree default, and mlx_lm's
# /v1/models raised
#
#   CacheNotFound: .../localharness/hf_root/hub
#
# The port stayed bound, the model list came back empty, and every generate
# request hung until the caller gave up. Four text lanes were unrunnable for
# hours and the only symptom anywhere else was models timing out, which reads
# as the model failing. #255.
#
# Resolved HERE rather than written into the plist by hand, so the value is
# this machine's own answer and a second machine gets its own.
_hf_env() {
  local pair out=""
  while IFS= read -r pair; do
    out+="    <key>${pair%%=*}</key><string>${pair#*=}</string>"$'\n'
  done < <(_hf_pairs)
  # One write by cat: bash 3.2's printf fails EINTR when a SIGCHLD lands mid-write; cat leaves SIGCHLD at its default. #2014.
  if [ -n "$out" ]; then cat <<<"${out%$'\n'}"; fi
}

# HF_ROOT and HF_HOME as the units get them, one NAME=value a line, from one env.sh run; the fit check runs under the same. #1616, #1881.
_hf_pairs() {
  (cd "$REPO" && . scripts/env.sh >/dev/null 2>&1 && for var in HF_ROOT HF_HOME; do
    if [ -n "${!var:-}" ]; then printf '%s=%s\n' "$var" "${!var}"; fi
  done)
  return 0
}

# Run a command with the unit's weights root, not the caller's: the fit check must read the server's gguf dir. #1616.
_as_unit() {
  local pair
  local -a pairs=()
  while IFS= read -r pair; do pairs+=("$pair"); done < <(_hf_pairs)
  env -u HF_ROOT -u HF_HOME -u LLAMACPP_MODELS_DIR ${pairs[@]+"${pairs[@]}"} "$@"
}

# uv for install's own calls: the caller's PATH, then the units' (an ssh shell has no Homebrew on PATH). #1616.
_find_uv() {
  (PATH="$PATH:$JOB_PATH"; command -v uv) && return 0
  echo "FATAL: uv not found on PATH ($PATH) or the units' PATH ($JOB_PATH); no unit was touched." >&2
  return 1
}

# One variable from env.sh run in the checkout; empty when env.sh refuses. #705.
_hf_var() {
  (cd "$REPO" && . scripts/env.sh >/dev/null 2>&1 && printf '%s' "${!1:-}")
}

# The weights root the agents get, exactly as _hf_env writes it; empty when env.sh refuses. #705.
_hf_root() {
  _hf_var HF_HOME
}

# The watchdog acts and files issues and the review files only once the owner sets these; a value given once is kept. #814, #1149.
# A serving home with no value of its own takes the eval home's, so its watchdog acts when the owner's does. #2551.
# An interactive node's server listens on the LAN with a key and pins only its lanes. #1562.
_watchdog_env() {
  local var val vars
  case "$1" in
    watchdog) vars="LH_WATCHDOG_ACT LH_WATCHDOG_FILE" ;;
    interactive) vars="LLAMACPP_HOST LLAMACPP_API_KEY_FILE INTERACTIVE_LANES LLAMACPP_BIN" ;;
    review) vars="LH_REVIEW_FILE" ;;
    *) return 0 ;;
  esac
  for var in $vars; do
    val="${!var:-}"
    if [ -n "$val" ]; then
      mkdir -p "$LH_HOME"
      printf '%s\n' "$val" > "$LH_HOME/$var"
    elif [ -f "$LH_HOME/$var" ]; then
      val="$(tr -d '[:space:]' < "$LH_HOME/$var")"
    elif [ "$1" = watchdog ] && [ "$LH_ROLE" = serving ] && [ -f "$EVAL_HOME/$var" ]; then
      val="$(tr -d '[:space:]' < "$EVAL_HOME/$var")"
    fi
    if [ -n "$val" ]; then
      printf '    <key>%s</key><string>%s</string>\n' "$var" "$val"
    fi
  done
  # An eval watchdog that knows the serving role is split off leaves the serving units' criteria to it. #2551.
  if [ "$1" = watchdog ] && [ "$LH_ROLE" != serving ] && [ "${LH_EVAL_SPLIT:-}" = 1 ]; then
    printf '    <key>LH_EVAL_SPLIT</key><string>1</string>\n'
  fi
  return 0
}

# A home's watchdog mode as its plist carries it: the shell's (serving only), else the first directory's file, else the second's; dry-run unless 1. #2551.
_wd_mode() {
  local dir v=""
  for dir in "$@"; do
    [ -f "$dir/LH_WATCHDOG_ACT" ] && { v="$(tr -d '[:space:]' < "$dir/LH_WATCHDOG_ACT")"; break; }
  done
  [ "$#" -gt 1 ] && [ -n "${LH_WATCHDOG_ACT:-}" ] && v="$LH_WATCHDOG_ACT"
  [ "$v" = 1 ] && echo 1 || echo dry-run
}

usage() {
  echo "usage: $0 {deploy|deploy-path|units|generate [DIR]|install|reinstall|uninstall|status|probe|dry-run}" >&2
  exit 2
}

# A server is kept alive; a periodic job is run on an interval and allowed to
# finish. Getting this backwards means either a sweep that never repeats or one
# that never stops.
_schedule() {
  local service="$1" p
  for p in "${PERIODIC[@]}"; do
    if [ "$p" = "$service" ] && { [ "$service" = watchdog ] || [ "$service" = energy ] || [ "$service" = delegations ] || [ "$service" = deploy ]; }; then
      # Every N minutes of every hour: a calendar, since an interval restarts at each load (#625).
      local m every="$WATCHDOG_EVERY_MIN"
      [ "$service" = energy ] && every="$ENERGY_EVERY_MIN"
      [ "$service" = delegations ] && every="$DELEGATIONS_EVERY_MIN"
      [ "$service" = deploy ] && every="$DEPLOY_EVERY_MIN"
      printf '  <key>StartCalendarInterval</key>\n  <array>\n'
      for m in $(seq 0 "$every" 59); do
        printf '    <dict><key>Minute</key><integer>%s</integer></dict>\n' "$m"
      done
      printf '  </array>\n'
      return
    fi
    if [ "$p" = "$service" ] && { [ "$service" = claude-news ] || [ "$service" = review ]; }; then
      local day="$CLAUDE_NEWS_WEEKDAY" hour="$CLAUDE_NEWS_HOUR"
      [ "$service" = review ] && day="$REVIEW_WEEKDAY" && hour="$REVIEW_HOUR"
      printf '  <key>StartCalendarInterval</key>\n  <array>\n'
      printf '    <dict><key>Weekday</key><integer>%s</integer><key>Hour</key><integer>%s</integer><key>Minute</key><integer>0</integer></dict>\n' \
        "$day" "$hour"
      printf '  </array>\n'
      return
    fi
    if [ "$p" = "$service" ]; then
      # No RunAtLoad: an install is not a schedule tick (#328).
      local hours="$DISCOVER_HOURS" minute=0 h
      [ "$service" = audit ] && hours="$AUDIT_HOURS"
      [ "$service" = ledger ] && hours="$LEDGER_HOURS"
      [ "$service" = morning ] && hours="$MORNING_HOURS" && minute="$MORNING_MINUTE"
      [ "$service" = sweep-check ] && hours="$SWEEP_CHECK_HOURS"
      [ "$service" = holdout-sample ] && hours="$HOLDOUT_SAMPLE_HOURS"
      printf '  <key>StartCalendarInterval</key>\n  <array>\n'
      for h in $hours; do
        printf '    <dict><key>Hour</key><integer>%s</integer><key>Minute</key><integer>%s</integer></dict>\n' "$h" "$minute"
      done
      printf '  </array>\n'
      return
    fi
  done
  if [ "$service" = ds4 ] || [ "$service" = interactive ]; then
    # Restart on a crash, not after a clean "nothing to serve" exit. #611, #1561.
    printf '  <key>RunAtLoad</key><true/>\n  <key>KeepAlive</key>\n  <dict><key>SuccessfulExit</key><false/></dict>\n'
    return
  fi
  printf '  <key>RunAtLoad</key><true/>\n  <key>KeepAlive</key><true/>\n'
}

# Serving units and a lone install keep Interactive; split-off eval units yield to serving. #2416.
_process_type() {
  if [ "${LH_EVAL_SPLIT:-}" = 1 ] && [[ " $EVAL_UNITS " == *" $1 "* ]]; then
    printf '  <key>ProcessType</key><string>Background</string>\n  <key>LowPriorityIO</key><true/>'
  else
    printf '  <key>ProcessType</key><string>Interactive</string>'
  fi
}

write_plist() {
  local service="$1" dest="$2"
  cat > "$dest/$PREFIX.$service.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.$service</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$DEPLOY/scripts/serve-$service.sh</string>
  </array>
$(_schedule "$service")
  <key>WorkingDirectory</key><string>$DEPLOY</string>
  <key>StandardOutPath</key><string>$LH_LOGS/$service.log</string>
  <key>StandardErrorPath</key><string>$LH_LOGS/$service.log</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>$JOB_PATH</string>
    <key>HOME</key><string>$HOME</string>
    <!-- stdout is a file here, so an unbuffered log is the only progress. -->
    <key>PYTHONUNBUFFERED</key><string>1</string>
    <!-- launchd reruns this unit on the linked release, so a store a deploy moved ahead is skipped quietly. #1959 -->
    <key>LH_UNIT</key><string>$service</string>
${ROLE_ENV}${UNIT_HF_ENV-$(_hf_env)}$(_watchdog_env "$service")  </dict>
$(_process_type "$service")
</dict>
</plist>
PLIST
}

# A running loop keeps the code it imported, so a deploy under it leaves it on the old code. #1000.
sweep_guard() {
  python3 -I "$REPO/harness/sweep_guard.py" "$LH_HOME" || exit 1
}

# An act on the machine's own units, refused from a home monitor.live_home() says is not the live one. #2008.
live_gate() {
  local home="$LH_HOME"
  # The serving home named for its eval home acts for that home's machine; the eval home itself must be the live one. #2416.
  [ "$LH_ROLE" = serving ] && [ "$LH_HOME" = "$EVAL_HOME-serving" ] && home="$EVAL_HOME"
  python3 -I "$REPO/harness/live_gate.py" "$home" "$@" || exit 1
}

# The queue's side of LH_DEPLOY_DURING_SWEEP=1: hold-for-deploy or release-for-deploy. #1675.
_queue_for_deploy() {
  local uv
  uv="$(_find_uv)" || return 1
  (cd "$REPO" && LH_QUEUE_HOLDER=$$ "$uv" run --quiet python -m harness.workqueue "$1-for-deploy")
}

# install or reinstall under the GPU lock. LH_DEPLOY_DURING_SWEEP=1 first holds the queue and stops its
# running jobs to resume after, so nothing relaunches what the guard stops; released however install ends. #1675.
_locked_install() {
  if [ "${LH_DEPLOY_DURING_SWEEP:-}" != 1 ]; then
    sweep_guard
    exec "$REPO/scripts/with-gpu-lock" --repair "$0" "$1"
  fi
  trap '_queue_for_deploy release || echo "could not release the queue held for the deploy: soh jobs resume" >&2' EXIT
  _queue_for_deploy hold || echo "could not hold the queue for the deploy; its jobs may start again" >&2
  sweep_guard
  "$REPO/scripts/with-gpu-lock" --repair "$0" "$1"
}

deploy() {
  sweep_guard
  # A serving home whose deploy is a link names a release the queue built and gated; install checks nothing out into it. #2553.
  if [ "$LH_ROLE" = serving ] && [ -L "$DEPLOY" ]; then
    echo "serving $DEPLOY is a link to $(readlink "$DEPLOY"): nothing is fetched or checked out; soh deploy now SHA --with-serving or soh deploy serving-update moves it"
    return 0
  fi
  git -C "$SRC" fetch -q origin main
  local want; want="$(git -C "$SRC" rev-parse origin/main)"
  # Two green PRs can merge into a red main; deploy only a commit whose tree the local gate passed. #870, #2442.
  python3 -I "$REPO/harness/deploy_guard.py" "$want" "$SRC" || exit 1
  if [ ! -e "$DEPLOY/.git" ]; then
    git -C "$SRC" worktree add -q --detach "$DEPLOY" "$want"
  elif [ -n "$(git -C "$DEPLOY" status --porcelain --untracked-files=no)" ]; then
    echo "FATAL: $DEPLOY has local edits. It only ever runs origin/main;" >&2
    echo "       move the edits to a branch elsewhere, then re-run." >&2
    exit 1
  else
    git -C "$DEPLOY" checkout -q --detach "$want"
  fi
  echo "deployed $(git -C "$DEPLOY" rev-parse --short HEAD) (origin/main) to $DEPLOY"
}

generate() {
  local dest="${1:-$LH_HOME/launchd}"
  mkdir -p "$dest" "$LH_LOGS"
  # env.sh once per run, not per unit: each run spawns dozens of processes, and a fork is slow under Git bash. #1881.
  UNIT_HF_ENV="$(_hf_env)"
  for service in $(units); do
    write_plist "$service" "$dest"
    echo "wrote $dest/$PREFIX.$service.plist"
  done
}

# Every path a unit reads that may sit on a protected volume: the weights root, and $LH_HOME's links onto /Volumes. #1516.
_probe_roots() {
  local l
  printf '%s\n' "$1"
  for l in "$LH_HOME"/*; do
    [ -L "$l" ] || continue
    case "$(readlink "$l")" in /Volumes/*) printf '%s\n' "$l" ;; esac
  done
  return 0
}

# Can a launchd agent actually read the weights volume?
#
# Checking from THIS shell proves nothing: the terminal already has the Full
# Disk Access the agent lacks. macOS TCC protects /Volumes and a background job
# has no way to ask for consent, so the volume stats fine, reports free space,
# appears in /Volumes -- and every read returns "Operation not permitted".
# mlx_lm turns that into a permanent hang inside os.listdir, with the server
# accepting connections and answering none, which is a genuinely horrible way
# to find out about a permission. So probe from inside launchd first, as the units run: /bin/bash, then this checkout's python.
preflight() {
  local probe="/tmp/localharness-preflight.$$"
  local label="$PREFIX.preflight.$$"   # per run: parallel suites share gui/$UID
  local root; root="$(_hf_root)"
  local wait_s="${PREFLIGHT_WAIT_S:-60}"
  if [ -z "$root" ]; then
    echo "FATAL: scripts/env.sh gives the agents no weights root, so there is nothing to probe:" >&2
    (cd "$REPO" && . scripts/env.sh >/dev/null) 2>&1 | sed 's/^/  /' >&2
    exit 1
  fi
  local roots=() r
  while IFS= read -r r; do roots+=("$r"); done < <(_probe_roots "$root")
  local quoted py
  quoted="$(printf '%q ' "${roots[@]}")"
  py="$(printf '%q' "$REPO/.venv/bin/python")"
  cat > "$probe.sh" <<PROBE
#!/bin/bash
echo started > "$probe.started"
for r in $quoted; do
  ls "\$r/" >/dev/null 2>&1 || { echo "denied \$r" > "$probe.out"; exit 0; }
done
if [ -x $py ] && ! $py -I -c 'import os, sys; [os.listdir(r) for r in sys.argv[1:]]' $quoted >/dev/null 2>&1; then
  echo "denied to python" > "$probe.out"; exit 0
fi
echo ok > "$probe.out"
PROBE
  chmod +x "$probe.sh"
  cat > "$probe.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$label</string>
<key>ProgramArguments</key><array><string>/bin/bash</string><string>$probe.sh</string></array>
<key>WorkingDirectory</key><string>$REPO</string>
<key>RunAtLoad</key><true/>
</dict></plist>
PLIST
  launchctl bootout "gui/$UID/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$UID" "$probe.plist" 2>/dev/null || true
  for _ in $(seq 1 $((wait_s * 2))); do [ -f "$probe.out" ] && break; sleep 0.5; done
  local verdict; verdict="$(cat "$probe.out" 2>/dev/null || echo unknown)"
  # Started and never finished: blocked in the kernel on a privacy consent. #1516.
  if [ "$verdict" = unknown ] && [ -f "$probe.started" ]; then verdict=pending; fi
  launchctl bootout "gui/$UID/$label" 2>/dev/null || true
  rm -f "$probe.sh" "$probe.plist" "$probe.out" "$probe.started"

  if [ "$verdict" = pending ]; then
    cat >&2 <<MSG
FATAL: consent pending: the launchd probe started reading ${roots[*]} and was still blocked after $wait_s s.

  macOS holds a read of a protected volume while it waits for a privacy
  consent, and a dialog may be open on this machine's screen. Every unit
  started now would block the same way. A launchd agent gets the read only
  through Full Disk Access on /bin/bash, the program launchd runs for it:
    System Settings > Privacy & Security > Full Disk Access
    /bin/bash must be listed and switched on (+, Cmd+Shift+G, /bin/bash, Open)
  The dialog grants only the program that asked; do not rely on it.

  Then re-run: ./scripts/launchd.sh probe
MSG
    exit 1
  fi
  if [ "$verdict" = unknown ]; then
    cat >&2 <<MSG
FATAL: the launchd probe of $root did not finish in $wait_s s.

  This says nothing about permissions: launchd did not run the probe, or it
  is still waiting on a slow or sleeping volume. Re-run with a longer wait:
    PREFLIGHT_WAIT_S=180 ./scripts/launchd.sh install
MSG
    exit 1
  fi
  if [ "$verdict" != "ok" ]; then
    cat >&2 <<MSG
FATAL: a launchd agent cannot read $root ($verdict).

  macOS TCC protects /Volumes, and a background job has no way to ask for
  consent. The volume stats fine and shows up in /Volumes, so nothing looks
  wrong until mlx_lm hangs forever inside os.listdir -- serving no requests
  and logging no error.

  To fix, grant Full Disk Access to the program launchd runs:
    System Settings > Privacy & Security > Full Disk Access > +
    add /bin/bash   (this is broad; a narrower option is to point these
                     units at a dedicated interpreter and grant only that)

  Then re-run: ./scripts/launchd.sh install

  Or skip launchd and start the services from a terminal that already has
  the access, which is what ./scripts/serve-*.sh do today.
MSG
    exit 1
  fi
}

#: `bootout` RETURNS BEFORE THE JOB IS GONE. It signals the process and the
#: label lives on until the teardown completes, so the bootstrap that follows
#: hits an already-loaded label and fails with "Bootstrap failed: 5: Input/
#: output error", which names neither the service nor the cause.
_await_unload() {
  local label="$1" left=50
  while [ "$left" -gt 0 ]; do
    launchctl print "gui/$UID/$label" >/dev/null 2>&1 || return 0
    left=$((left - 1))
    sleep 0.2
  done
  return 1
}

# The pid of a label's live run; empty when it is idle or not loaded. #794.
_live_pid() {
  local out
  out="$(launchctl print "gui/$UID/$1" 2>/dev/null)" || return 0
  awk '/^\tpid = /{print $3; exit}' <<<"$out"
}

# Units no release runs any more go, whatever the role. #2015.
drop_retired() {
  local p
  for p in "${RETIRED[@]}"; do
    if launchctl print "gui/$UID/$PREFIX.$p" >/dev/null 2>&1; then
      launchctl bootout "gui/$UID/$PREFIX.$p"
    fi
    if [ -f "$AGENTS/$PREFIX.$p.plist" ]; then
      rm -f "$AGENTS/$PREFIX.$p.plist"
      echo "removed $PREFIX.$p (retired)"
    fi
  done
  return 0
}

# A node unloads the units an earlier install of a wider role left behind.
drop_periodic() {
  local p dropped="${SCHEDULER_ONLY[*]}"
  [ "$LH_ROLE" = scheduler ] && dropped=""
  [ "$LH_ROLE" = interactive ] && dropped="$(for p in $SERVICES; do [ "$p" = interactive ] || echo "$p"; done)"
  [ "$LH_ROLE" = serving ] && dropped="$(for p in $SERVICES; do case " $SERVING_UNITS " in (*" $p "*) ;; (*) echo "$p" ;; esac; done)"
  [ "$LH_ROLE" = scheduler ] && [ "${LH_EVAL_SPLIT:-}" = 1 ] && dropped="$SERVING_HANDED_OVER"
  for p in $dropped; do
    if launchctl print "gui/$UID/$PREFIX.$p" >/dev/null 2>&1; then
      launchctl bootout "gui/$UID/$PREFIX.$p"
    fi
    rm -f "$AGENTS/$PREFIX.$p.plist"
    echo "removed $PREFIX.$p (LH_ROLE=$LH_ROLE)"
  done
}

# Run the copy deploy just checked out, or units added by the deployed commit are never installed. #821.
_run_deployed() {
  [ "${LH_REEXECED:-}" = 1 ] && return 0
  [ "$(cksum < "$DEPLOY/scripts/launchd.sh")" = "$SELF_SUM" ] && return 0
  echo "re-running as the deployed $DEPLOY/scripts/launchd.sh"
  LH_REEXECED=1 LH_REPO="$SRC" LH_DEPLOY="$DEPLOY" exec bash "$DEPLOY/scripts/launchd.sh" "$@"
}

install_units() {
  local UV
  UV="$(_find_uv)" || exit 1
  # reinstall: a queue deploy already switched DEPLOY to this release, so nothing is checked out. #1506.
  if [ "${1:-}" != reinstall ]; then
    deploy
    _run_deployed install
  fi
  # soh and lh on PATH run the live release; a foreign file there is reported, not a reason to stop the install. #2126.
  /bin/bash "$DEPLOY/scripts/path-shim.sh" install >&2 || echo "WARN: a soh/lh shim was not written (see above); the post-switch smoke checks soh on PATH" >&2
  preflight
  [ "${1:-}" = reinstall ] || _record_install_env
  mkdir -p "$AGENTS"
  local before
  before="$(_unit_sums)"
  generate "$AGENTS" >/dev/null
  local failed="" deferred="" refused=""
  local was="" pid
  for service in $(units); do
    # A bootout signals a periodic job mid-run, and the run is lost without a trace. #794.
    pid=""
    case " ${PERIODIC[*]} " in *" $service "*) pid="$(_live_pid "$PREFIX.$service")" ;; esac
    if [ -n "$pid" ]; then
      deferred="$deferred $service"
      echo "NOT reloading $PREFIX.$service: a run is live (pid $pid) and bootout would kill it" >&2
      continue
    fi
    if [ "$service" = interactive ] && ! (cd "$DEPLOY" && _as_unit "$UV" run python -m harness.interactive check); then
      # The pinned set must fit beside the largest eval pair, or it is not served at all. #1561.
      if launchctl print "gui/$UID/$PREFIX.$service" >/dev/null 2>&1; then
        launchctl bootout "gui/$UID/$PREFIX.$service"
      fi
      refused="$refused $service"
      continue
    fi
    if [ "$service" = worker ]; then
      # Reloading the worker kills its running job, so let that job finish first. #577.
      echo "waiting for any running queued job to finish before reloading the worker"
      if ! was=$(cd "$DEPLOY" && LH_QUEUE_HOLDER=$$ "$UV" run python -m harness.workqueue quiesce); then
        if [ "$was" = not-quiesced ]; then
          # A job outlived queue_quiesce_timeout: a reload would kill it, so the worker stays as it is. #1762.
          echo "NOT reloading $PREFIX.worker: its running job outlived the quiesce deadline (see above)" >&2
          failed="$failed worker"
          continue
        fi
        echo "could not quiesce the queue; reloading the worker anyway" >&2
        was=""
      fi
    fi
    # KEEP GOING AND REPORT. `set -e` here left the machine running a MIX of
    # old and new agents and said only that something failed, which is worse
    # than either all-old or all-new because nothing on it is a known state.
    if _reload "$service"; then
      if [ "$service" = worker ] && [ "$was" = was-running ]; then
        (cd "$DEPLOY" && "$UV" run soh jobs resume >/dev/null)
      fi
    else
      failed="$failed $service"
    fi
  done
  # An every-minute unit is nearly always mid-run when install reaches it, so wait out the run. #1058.
  if [ -n "$deferred" ]; then
    local end=$((SECONDS + DEFER_WAIT_S)) still
    echo "waiting up to ${DEFER_WAIT_S}s for the live run of:$deferred"
    while :; do
      still=""
      for service in $deferred; do
        if [ -n "$(_live_pid "$PREFIX.$service")" ]; then
          still="$still $service"
        elif ! _reload "$service"; then
          failed="$failed $service"
        fi
      done
      deferred="$still"
      [ -n "$deferred" ] && [ "$SECONDS" -lt "$end" ] || break
      sleep 1
    done
  fi
  drop_retired
  if [ "$LH_ROLE" != scheduler ] || [ "${LH_EVAL_SPLIT:-}" = 1 ]; then drop_periodic; fi
  # A deferral is not a failure: the unit runs the deploy path, so its next run starts the deployed code. #1521.
  if [ -n "$deferred" ]; then
    local now same="" stale=""
    now="$(_unit_sums)"
    for service in $deferred; do
      if [ "$(_sum_of "$service" "$before")" = "$(_sum_of "$service" "$now")" ]; then
        same="$same $service"
      else
        stale="$stale $service"
      fi
    done
    echo >&2
    [ -z "$same" ] || echo "deferred:$same -- mid-run; its unit is unchanged, so its next run starts the deployed code." >&2
    [ -z "$stale" ] || echo "deferred:$stale -- mid-run, and its unit changed: it keeps the old unit until the next install. Re-run install after it finishes." >&2
  fi
  # monit watches the machine through every deploy, so an install leaves it loaded or says it is not. #1521.
  if [ -f "$AGENTS/$PREFIX.monit.plist" ] && ! (cd "$DEPLOY" && "$UV" run --quiet soh monitor install); then
    failed="$failed monit"
  fi
  if [ -n "$failed" ]; then
    echo >&2
    echo "not loaded:$failed -- the rest are running, so this machine is" >&2
    echo "part old and part new. Re-run install." >&2
    return 1
  fi
  # A launchd job can be refused the LAN while Terminal is not: Local Network privacy. #739.
  local blocked=0
  if ! /bin/bash "$DEPLOY/scripts/lan-probe.sh"; then
    echo "the gateway is loaded but launchd cannot reach a serving node; see above" >&2
    blocked=1
  fi
  if [ -n "$refused" ]; then
    echo "refused:$refused -- harness.interactive check did not pass; see above" >&2
    blocked=1
  fi
  # A node with no machine fingerprint files every run it serves under no machine (#781); one whose sha256 nodes.yaml contradicts, a wrong digest (#1683).
  if ! (cd "$DEPLOY" && "$UV" run python -m harness.nodes check); then
    echo "a serving node has no machine fingerprint or a contradicted sha256 in nodes.yaml, see above" >&2
    blocked=1
  fi
  # A serving home keeps no store of its own, so its audit is that launchd holds exactly its units. #2418, #1707.
  [ "$LH_ROLE" = serving ] && sleep "$AUDIT_SETTLE_S"
  if [ "$LH_ROLE" = serving ] && ! _audit_units; then
    echo "the serving home's loaded units are not the serving set; see above" >&2
    return 1
  fi
  # The deploy is not done until the store it now serves passes the audit; an interactive node serves none. #492, #1562.
  if [ "$LH_ROLE" != interactive ] && [ "$LH_ROLE" != serving ] && ! /bin/bash "$DEPLOY/scripts/serve-audit.sh"; then
    echo "the deployed units are loaded but the live store FAILS its audit; see above" >&2
    return 1
  fi
  [ "$blocked" -eq 0 ] || return 1
  echo
  echo "Give them a moment, then: ./scripts/smoke.sh"
}

# Fails naming each unit launchd holds beyond this role's set, or lacks from it; a disabled one counts as present, as install does. #2418.
_audit_units() {
  local service want extra="" missing=""
  want=" $(units | tr '\n' ' ') "
  for service in $SERVICES; do
    if launchctl print "gui/$UID/$PREFIX.$service" >/dev/null 2>&1; then
      case "$want" in *" $service "*) ;; *) extra="$extra $service" ;; esac
    elif ! _disabled "$PREFIX.$service"; then
      case "$want" in *" $service "*) missing="$missing $service" ;; esac
    fi
  done
  if [ -n "$extra$missing" ]; then
    echo "loaded units are not the $LH_ROLE set:${extra:+ extra$extra;}${missing:+ missing$missing}" >&2
    return 1
  fi
  _audit_crashes
}

# KeepAlive units this role loads that hold no pid and last exited non-zero: a crash loop the set check cannot see. #2539.
_crashed_units() {
  local service p periodic out
  for service in $(units); do
    periodic=""
    for p in "${PERIODIC[@]}"; do [ "$p" = "$service" ] && periodic=1; done
    [ -n "$periodic" ] && continue
    out="$(launchctl print "gui/$UID/$PREFIX.$service" 2>/dev/null)" || continue
    printf '%s\n' "$out" | awk -v s="$service" '
      /^[[:space:]]*pid = [0-9]+/ {pid = 1}
      /^[[:space:]]*last exit code = / {code = $NF}
      END {if (!pid && code ~ /^[1-9][0-9]*$/) print s, code}'
  done
}

# Waits up to LH_AUDIT_SETTLE_S for a unit to come up, then names each one still down with its log tail. #2539.
_audit_crashes() {
  local waited=0 settle="$AUDIT_SETTLE_S" bad line
  while :; do
    bad="$(_crashed_units)"
    [ -z "$bad" ] && return 0
    [ "$waited" -ge "$settle" ] && break
    sleep 1
    waited=$((waited + 1))
  done
  while read -r line; do
    echo "$PREFIX.${line% *} has no pid and last exited ${line#* }; tail of $LH_LOGS/${line% *}.log:" >&2
    if [ -f "$LH_LOGS/${line% *}.log" ]; then tail -n 20 "$LH_LOGS/${line% *}.log" >&2; else echo "no log at $LH_LOGS/${line% *}.log" >&2; fi
  done <<< "$bad"
  return 1
}

# "service=cksum" per periodic unit file, so install can tell whether a deferred unit's definition changed.
_unit_sums() {
  local p
  for p in "${PERIODIC[@]}"; do
    [ -f "$AGENTS/$PREFIX.$p.plist" ] && printf '%s=%s\n' "$p" "$(cksum < "$AGENTS/$PREFIX.$p.plist" | tr ' ' _)"
  done
  return 0
}

_sum_of() {
  printf '%s\n' "$2" | awk -F= -v s="$1" '$1 == s {print $2; exit}'
}

# print-disabled says "label" => disabled (macOS 13+) or => true (older).
_disabled() {
  launchctl print-disabled "gui/$UID" 2>/dev/null |
    awk -v l="\"$1\"" '$1 == l && ($3 == "disabled" || $3 == "true") {f = 1} END {exit !f}'
}

# bootout first so `install` is re-runnable: bootstrap on an already-loaded label fails.
_reload() {
  launchctl bootout "gui/$UID/$PREFIX.$1" 2>/dev/null || true
  _await_unload "$PREFIX.$1" || true
  # `launchctl disable` is someone's deliberate choice, not a failed load. #1564.
  if _disabled "$PREFIX.$1"; then
    echo "NOT loading $PREFIX.$1: launchctl disable is in force. Re-enable with: launchctl enable gui/$UID/$PREFIX.$1 && scripts/launchd.sh install" >&2
    return 0
  fi
  if launchctl bootstrap "gui/$UID" "$AGENTS/$PREFIX.$1.plist"; then
    echo "loaded $PREFIX.$1"
    return 0
  fi
  echo "FAILED to load $PREFIX.$1" >&2
  return 1
}

# What an install of the serving home would do, read from this script's own answers and launchd's read-only `print`; nothing is written, loaded or stopped. #2532, #2322.
dry_run() {
  local service state lanes watchdog_owners self="./scripts/launchd.sh" refused="" own="LH_ROLE=serving LOCALHARNESS_HOME=$LH_HOME LH_EVAL_HOME=$EVAL_HOME"
  [ "$LH_ROLE" = serving ] || { echo "dry-run shows the serving home's install: give it LH_ROLE=serving, LOCALHARNESS_HOME and LH_EVAL_HOME" >&2; exit 2; }
  if [ "$LH_HOME" != "$EVAL_HOME-serving" ]; then
    refused="install would be refused by the live gate: the serving home must be $EVAL_HOME-serving, not $LH_HOME"
  fi
  eval_store="$(cd "$REPO" && env -u LH_ROLE PYTHONDONTWRITEBYTECODE=1 LOCALHARNESS_HOME="$EVAL_HOME" python3 -m harness.store 2>&1 | tail -1)"
  serving_store="$(cd "$REPO" && PYTHONDONTWRITEBYTECODE=1 LOCALHARNESS_HOME="$LH_HOME" LH_EVAL_HOME="$EVAL_HOME" python3 -m harness.store --serving 2>&1 | tail -1)"
  if [ -z "$eval_store" ] || [ "$eval_store" != "$serving_store" ]; then
    refused="${refused:+$refused; }the homes would work different stores (eval home: ${eval_store:-unresolved}; serving home: ${serving_store:-unresolved}): the serving home must use the eval home's store"
  fi
  eval_rows="$(cd "$REPO" && env -u LH_ROLE PYTHONDONTWRITEBYTECODE=1 LOCALHARNESS_HOME="$EVAL_HOME" python3 -m harness.store --probe-rows 2>&1 | tail -1)"
  serving_rows="$(cd "$REPO" && PYTHONDONTWRITEBYTECODE=1 LOCALHARNESS_HOME="$LH_HOME" LH_EVAL_HOME="$EVAL_HOME" python3 -m harness.store --serving --probe-rows 2>&1 | tail -1)"
  [ "$eval_rows" = "$serving_rows" ] || refused="${refused:+$refused; }the homes would keep probe rows apart (eval home: ${eval_rows:-unresolved}; serving home: ${serving_rows:-unresolved}): soh serving would see none"
  eval_nodes="$(cd "$REPO" && env -u LH_ROLE PYTHONDONTWRITEBYTECODE=1 LOCALHARNESS_HOME="$EVAL_HOME" python3 -m harness.nodes path 2>&1 | tail -1)"
  serving_nodes="$(cd "$REPO" && PYTHONDONTWRITEBYTECODE=1 LOCALHARNESS_HOME="$LH_HOME" LH_EVAL_HOME="$EVAL_HOME" python3 -m harness.nodes path --serving 2>&1 | tail -1)"
  [ "$eval_nodes" = "$serving_nodes" ] || refused="${refused:+$refused; }the homes would read different nodes files (eval home: ${eval_nodes:-unresolved}; serving home: ${serving_nodes:-unresolved}): the serving gateway would route no node model to its node"
  lanes="${INTERACTIVE_LANES:-}"
  [ -z "$lanes" ] && [ -f "$LH_HOME/INTERACTIVE_LANES" ] && lanes="$(tr -d '[:space:]' < "$LH_HOME/INTERACTIVE_LANES")"
  lanes="$(printf '%s' "${lanes:-decide,extract,code}" | tr ',' ' ')"
  echo "DRY RUN of the serving home install: nothing is written, loaded, stopped or started."
  echo
  echo "homes"
  echo "  serving home   $LH_HOME (own logs and role file; install writes it)"
  echo "  eval home      $EVAL_HOME (keeps the store, worker, eval router, mlx, discover and its own watchdog)"
  echo "  store, eval home     $eval_store"
  echo "  store, serving home  $serving_store (the machine's one store: no claim, no queue or deploy settle from this home)"
  if [ -e "$DEPLOY/.git" ]; then echo "  release link  $DEPLOY (exists)"; else echo "  release link  $DEPLOY (install creates it from origin/main)"; fi
  echo "  probe rows, eval home     $eval_rows"
  echo "  probe rows, serving home  $serving_rows (the shipped rows, yielders, cuts and reloads are the eval home's)"
  echo "  nodes file, eval home     $eval_nodes"
  echo "  nodes file, serving home  $serving_nodes (the node record, drain and reach files, gateway mark and key file, limit cuts and delegation spools are the eval home's too)"
  echo "  shared by both homes on purpose: $SHARED_MACHINE"
  echo "  interactive.json is written by the serving home's interactive server, in the eval home: $EVAL_HOME/interactive.json (the eval home's readers find it there)"
  echo
  echo "watchdog (acts only where LH_WATCHDOG_ACT=1; anything else is a dry run that only reports)"
  echo "  eval home     act=$(_wd_mode "$EVAL_HOME")"
  echo "  serving home  act=$(_wd_mode "$LH_HOME" "$EVAL_HOME")"
  watchdog_owners="$(cd "$REPO" && PYTHONDONTWRITEBYTECODE=1 LOCALHARNESS_HOME="$LH_HOME" LH_EVAL_HOME="$EVAL_HOME" python3 -m harness.watchdog --owners 2>/dev/null)"
  [ -n "$watchdog_owners" ] && printf '%s\n' "$watchdog_owners" | sed 's/^/  /'
  echo "  each criterion has one acting home; the other skips it, so nothing is acted on or filed twice"
  echo
  echo "units the serving home installs (label prefix $PREFIX, the eval home keeps $EVAL_PREFIX)"
  for service in $(units); do
    state="not loaded"
    launchctl print "gui/$UID/$PREFIX.$service" >/dev/null 2>&1 && state="loaded now"
    _disabled "$PREFIX.$service" && state="disabled"
    printf '  %-44s runs serve-%s.sh, log %s/%s.log, ProcessType Interactive, %s\n' "$PREFIX.$service" "$service" "$LH_LOGS" "$service" "$state"
  done
  echo
  echo "gateway port"
  echo "  gateway ${GATEWAY_PORT:-4000}, interactive ${INTERACTIVE_PORT:-8083}, mcp ${MCP_PORT:-8899}, tts ${TTS_PORT:-8890}: the same ports, so no client config changes"
  echo "  the eval home's copies hold those ports now and are retired first, then the serving copies bind them (seconds without a gateway)"
  echo
  echo "units the eval home gives up (its install with LH_EVAL_SPLIT=1 boots them out and removes their plists)"
  for service in $SERVING_HANDED_OVER; do
    state="not loaded"
    launchctl print "gui/$UID/$EVAL_PREFIX.$service" >/dev/null 2>&1 && state="loaded now"
    printf '  %-44s %s\n' "$EVAL_PREFIX.$service" "$state"
  done
  echo "  its worker, eval, mlx and discover units become ProcessType Background with low priority IO"
  echo
  echo "lanes moved to the serving home: $lanes (the interactive server's pinned set, port ${INTERACTIVE_PORT:-8083})"
  echo "lanes not moved: the eval router (8082) and mlx (8081) stay in the eval home; the gateway reaches them as a client"
  echo "capacity: the eval home keeps reading in-process memory accounting until its capacity_source knob is set to file; this install does not set it"
  echo
  echo "install, in a quiet hour, each step under the gpu lock the script takes itself"
  echo "  1. LOCALHARNESS_HOME=$EVAL_HOME LH_EVAL_SPLIT=1 $self install"
  echo "  2. $own $self install"
  echo "  3. $own $self audit-units, then LOCALHARNESS_HOME=$EVAL_HOME LH_EVAL_SPLIT=1 $self audit-units"
  echo "     the gateway is down from the end of step 1 until step 2 loads its copy: run them back to back"
  echo "  4. soh drill accept baseline, then the hostile drill (soh drill accept judge <id> afterwards)"
  echo
  echo "rollback"
  echo "  1. $own $self uninstall"
  echo "  2. LOCALHARNESS_HOME=$EVAL_HOME LH_EVAL_SPLIT=0 $self install"
  echo "  the serving home's directory and store are left in place; capacity_source was never changed, so nothing else reverts"
  if [ -n "$refused" ]; then
    echo >&2
    echo "$refused" >&2
    return 1
  fi
  return 0
}

uninstall_units() {
  for service in $SERVICES; do
    launchctl bootout "gui/$UID/$PREFIX.$service" 2>/dev/null || true
    rm -f "$AGENTS/$PREFIX.$service.plist"
    echo "removed $PREFIX.$service"
  done
}

status() {
  if [ -e "$DEPLOY/.git" ]; then
    echo "running $(git -C "$DEPLOY" rev-parse --short HEAD) from $DEPLOY;" \
         "origin/main is $(git -C "$SRC" rev-parse --short origin/main)"
  else
    echo "no deploy checkout at $DEPLOY: run install"
  fi
  for service in $SERVICES; do
    printf '%-12s ' "$service"
    # First match only: launchctl print reports the job state and then several
    # "active" lines for its endpoints, which read as three answers to one
    # question.
    launchctl print "gui/$UID/$PREFIX.$service" 2>/dev/null \
      | awk '/^\tstate = /{print $3; found=1; exit} END{if(!found) print "not loaded"}'
  done
}

case "${1:-}" in
  deploy)    deploy ;;
  # The one definition of DEPLOY; harness/paths.py asks here. #455.
  deploy-path) printf '%s\n' "$DEPLOY" ;;
  # This role's units, then each SoHoT unit launchd has loaded or holds disabled; a node deploy compares them. #1707.
  units)
    for service in $(units); do echo "want $service"; done
    for service in $SERVICES; do
      if launchctl print "gui/$UID/$PREFIX.$service" >/dev/null 2>&1; then echo "loaded $service"
      elif _disabled "$PREFIX.$service"; then echo "disabled $service"; fi
    done ;;
  audit-units) _audit_units ;;
  dry-run) dry_run ;;
  generate)
    shift
    if [ -n "${1:-}" ] && [ -d "$1" ] && [ -d "$AGENTS" ] && [ "$(cd "$1" && pwd -P)" = "$(cd "$AGENTS" && pwd -P)" ]; then
      live_gate "launchd.sh generate into $AGENTS (launchd loads those plists at login)"
    fi
    generate "${1:-}" ;;
  probe)     preflight && echo "ok: a launchd agent can read $(_hf_root)" ;;
  install)
    live_gate "launchd.sh install (bootout and bootstrap of $PREFIX.* in gui/$UID)"
    # Restarting a model server mid-run killed 32 requests on 2026-10-04, so
    # wait for any model-loading run to finish first. #314.
    if [ "${LH_GPU_LOCK_HELD:-}" != 1 ]; then
      _locked_install install
      exit
    fi
    install_units ;;
  reinstall)
    live_gate "launchd.sh reinstall (bootout and bootstrap of $PREFIX.* in gui/$UID)"
    if [ "${LH_GPU_LOCK_HELD:-}" != 1 ]; then
      _locked_install reinstall
      exit
    fi
    install_units reinstall ;;
  restart)
    # One loaded service, after any model-loading run. A no-op when the
    # service is not loaded (another machine, or not installed). #319.
    # --repair: recovering a serving unit must not wait on the store. #1667.
    label="$PREFIX.${2:?usage: $0 restart SERVICE}"
    live_gate "launchd.sh restart (launchctl kickstart of $label)" --serving
    launchctl print "gui/$UID/$label" >/dev/null 2>&1 || exit 0
    "$REPO/scripts/with-gpu-lock" --repair launchctl kickstart -k "gui/$UID/$label" ;;
  uninstall) live_gate "launchd.sh uninstall (bootout of $PREFIX.* in gui/$UID)"; uninstall_units ;;
  status)    status ;;
  *)         usage ;;
esac
