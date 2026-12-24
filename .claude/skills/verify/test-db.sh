#!/usr/bin/env bash
# A throwaway Postgres for tests, on macOS (Homebrew) or Linux (a cloud session).
#   test-db.sh start [port]   prints its FH_TEST_DATABASE_URL
#   test-db.sh stop [port]    stops it and deletes its files
set -euo pipefail

port="${2:-54329}"
dir="/tmp/fh-verify-pg-$port"
bin="$(ls -d /opt/homebrew/opt/postgresql@17/bin /usr/local/opt/postgresql@17/bin \
  /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -1 || true)"
[ -n "$bin" ] || { echo "No Postgres server found. Install version 17, or set FH_TEST_DATABASE_URL." >&2; exit 1; }

# Homebrew's server won't start without a real locale; a bare Linux box may only have C.UTF-8.
if [ "$(uname)" = Darwin ]; then export LC_ALL=en_US.UTF-8; else export LC_ALL=C.UTF-8; fi

# Postgres refuses to run as root, which is what a cloud session usually is.
pg() {
  local tool="$1"; shift
  if [ "$(id -u)" = 0 ]; then (cd / && runuser -u postgres -- "$bin/$tool" "$@"); else "$bin/$tool" "$@"; fi
}

case "${1:-}" in
  start)
    # Never share one: the DB tests drop every table.
    [ ! -e "$dir" ] || { echo "$dir exists: another session may be using it. Try another port." >&2; exit 1; }
    pg initdb -D "$dir" -U fh --auth=trust -E UTF8 >/dev/null
    # TCP only: a socket's path has a length limit that scratch folders exceed.
    pg pg_ctl -D "$dir" -l "$dir/server.log" -w start \
      -o "-p $port -c unix_socket_directories='' -c listen_addresses=localhost" >/dev/null \
      || { cat "$dir/server.log" >&2; rm -rf "$dir"; exit 1; }
    pg createdb -h localhost -p "$port" -U fh fh_test
    echo "postgresql://fh@localhost:$port/fh_test"
    ;;
  stop)
    pg pg_ctl -D "$dir" -m fast -w stop >/dev/null
    rm -rf "$dir"
    ;;
  *) echo "usage: test-db.sh start|stop [port]" >&2; exit 2 ;;
esac
