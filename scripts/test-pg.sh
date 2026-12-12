#!/usr/bin/env bash
# A test-only native Postgres on a Unix socket for `make test-postgres`: no TCP, so no ephemeral-port ceiling. #2210
#   test-pg.sh ensure | stop | run 'COMMAND'    (run: COMMAND against the cluster, its connect counts printed; tests take a schema each)
set -euo pipefail

: "${LH_HOME:=${LOCALHARNESS_HOME:-$HOME/localharness}}"
PG_HOME="${SOHOT_TEST_PG_HOME:-$LH_HOME/test-pg}"
DATA="$PG_HOME/data"
SOCK="$PG_HOME/sock"
PORT=55433
ROLE=discovery
DB=discovery
LOCK="$PG_HOME/lock"
# macOS postmaster dies "became multithreaded during startup" without a locale in its environment (a queued job has none). #2214
export LC_ALL=C

bin() {
  local prefix
  if prefix="$(brew --prefix postgresql@16 2>/dev/null)" && [ -x "$prefix/bin/postgres" ]; then echo "$prefix/bin"; return; fi
  [ -x /opt/homebrew/opt/postgresql@16/bin/postgres ] && { echo /opt/homebrew/opt/postgresql@16/bin; return; }
  echo "test-pg: install postgresql@16 (brew install postgresql@16), or make test-postgres PG_BACKEND=docker" >&2
  return 1
}

# The lock and its steal claim are symlinks to their holder's pid: created atomically, and a dead holder's is reclaimable. #2216 #2218
dead() {
  local pid="$1"
  [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null
}

locked() {
  local waited=0 lock="$LOCK" steal="$LOCK.steal" holder claimant
  until ln -s "$$" "$lock" 2>/dev/null; do
    holder="$(readlink "$lock" 2>/dev/null)" || holder=""
    if dead "$holder"; then
      rmdir "$steal" 2>/dev/null
      if ln -s "$$" "$steal" 2>/dev/null; then
        [ "$(readlink "$lock" 2>/dev/null)" = "$holder" ] && rm -f "$lock"
        rm -f "$steal"
        continue
      fi
      claimant="$(readlink "$steal" 2>/dev/null)" || claimant=""
      if dead "$claimant" && [ "$(readlink "$steal" 2>/dev/null)" = "$claimant" ]; then rm -f "$steal"; continue; fi
    fi
    [ "$waited" -ge 120 ] && { echo "test-pg: lock held 120 s: $lock" >&2; return 1; }
    sleep 1; waited=$((waited + 1))
  done
  trap 'rm -f "$LOCK"' EXIT
}

server_opts() {
  echo "-c listen_addresses='' -c unix_socket_directories=$SOCK -p $PORT -c max_connections=500 -c fsync=off -c synchronous_commit=off -c full_page_writes=off" \
    "-c logging_collector=on -c log_directory=$PG_HOME/log -c log_filename=pg-%a-%H.log -c log_truncate_on_rotation=on -c log_rotation_age=1h -c log_rotation_size=0" \
    "-c log_min_error_statement=fatal -c log_checkpoints=off"
}

start_failed() {
  echo "test-pg: the cluster did not start; the end of its log:" >&2
  local f newest=""
  for f in "$PG_HOME"/log/*.log; do [ -f "$f" ] && { [ -z "$newest" ] || [ "$f" -nt "$newest" ]; } && newest="$f"; done
  tail -n 20 "$PG_HOME/pg.log" ${newest:+"$newest"} >&2
}

ensure() {
  local b; b="$(bin)"
  mkdir -p "$PG_HOME" "$SOCK"
  ( locked
    [ -f "$DATA/PG_VERSION" ] || "$b/initdb" -D "$DATA" -U "$ROLE" --auth=trust --locale=C --encoding=UTF8 >/dev/null
    if ! "$b/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
      : > "$PG_HOME/pg.log"
      "$b/pg_ctl" -D "$DATA" -l "$PG_HOME/pg.log" -w -o "$(server_opts)" start >/dev/null || { start_failed; exit 1; }
    fi
    grep -q 1 < <("$b/psql" -h "$SOCK" -p "$PORT" -U "$ROLE" -d postgres -Atc "select 1 from pg_database where datname = '$DB'") \
      || "$b/createdb" -h "$SOCK" -p "$PORT" -U "$ROLE" "$DB"
  )
}

run() {
  local b stats status=0; b="$(bin)"
  ensure
  stats="$(mktemp)"
  PGHOST="$SOCK" PGPORT="$PORT" PGUSER="$ROLE" PGPASSWORD=test PGDATABASE="$DB" SOHOT_PG_STATS="$stats" sh -c "$1" || status=$?
  awk '/^!/ {print "retried on: " substr($0, 3); next} {c += $1; r += $2} END {printf "postgres connects through psycopg: %d, retries: %d\n", c, r}' "$stats"
  rm -f "$stats"
  return "$status"
}

case "${1:-}" in
  ensure) ensure ;;
  stop) "$(bin)/pg_ctl" -D "$DATA" -m fast stop ;;
  run) run "$2" ;;
  *) echo "usage: test-pg.sh ensure | stop | run COMMAND" >&2; exit 2 ;;
esac
