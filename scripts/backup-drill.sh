#!/usr/bin/env bash
# The restore drill (ADR 0031): proves the newest backup can be loaded into an empty database and
# that every table comes back byte for byte. Run it yourself, from this laptop, whenever you want
# proof (the exit test of M3's Phase 5 asks for it; once a month after that is plenty):
#
#   scripts/backup-drill.sh
#
# It starts a throwaway Postgres in a temporary folder (port 54330, so it can't clash with the test
# server), reads the BACKUP bucket's token from Secret Manager into this one process, restores the
# newest backup into a database called fh_scratch, and prints the row counts and whether they match.
# Then it stops the throwaway server and deletes it. It never touches prod: the database it restores
# into is the one it just made, and the prod database URL is never read.
#
# Needs: gcloud signed in (the same one you run scripts/fh-prod.sh with), uv, and Homebrew's
# postgresql@17 (docs/reference/engineering-notes.md). PGBIN overrides where its binaries are.
set -euo pipefail

PGBIN="${PGBIN:-/usr/local/opt/postgresql@17/bin}"
PORT=54330
[[ -x "$PGBIN/initdb" ]] || { echo "no Postgres binaries at $PGBIN (set PGBIN)" >&2; exit 1; }
command -v gcloud >/dev/null || { echo "gcloud isn't on PATH" >&2; exit 1; }
cd "$(dirname "${BASH_SOURCE[0]}")/.."

work="$(mktemp -d)"
stop() {
  "$PGBIN/pg_ctl" -D "$work/data" -m fast stop >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap stop EXIT

secret() { gcloud secrets versions access latest --secret "$1"; }
FH_R2_ENDPOINT="$(secret fh-r2-endpoint)"
FH_BACKUP_R2_ACCESS_KEY_ID="$(secret fh-backup-r2-access-key-id)"
FH_BACKUP_R2_SECRET_ACCESS_KEY="$(secret fh-backup-r2-secret-access-key)"
export FH_R2_ENDPOINT FH_BACKUP_R2_ACCESS_KEY_ID FH_BACKUP_R2_SECRET_ACCESS_KEY

echo "-> the newest backup, read back from the backup bucket" >&2
uv run fh backup verify

echo "-> a throwaway Postgres on port $PORT" >&2
export LC_ALL=en_US.UTF-8
"$PGBIN/initdb" -D "$work/data" -U fh --auth=trust -E UTF8 >/dev/null
"$PGBIN/pg_ctl" -D "$work/data" \
  -o "-p $PORT -c unix_socket_directories='' -c listen_addresses=localhost" \
  -l "$work/server.log" -w start >/dev/null
"$PGBIN/createdb" -h localhost -p "$PORT" -U fh fh_scratch

echo "-> restoring into fh_scratch" >&2
DATABASE_URL="postgresql://fh@localhost:$PORT/fh_scratch" uv run fh backup restore --migrate
echo "Drill passed: the newest backup restores, and every table matches its checksum."
