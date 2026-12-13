#!/usr/bin/env bash
# Restore a backup made by deploy/backup.sh.
#   deploy/restore.sh --check db-….dump.age KEY            restore into a scratch database, count rows, drop it
#   deploy/restore.sh --yes   db-….dump.age KEY [files-….tgz.age]   overwrite the live database (and files)
# KEY is the age identity file (the private key).
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:-}
dump=${2:-}
key=${3:-}
files=${4:-}
if { [ "$mode" != --check ] && [ "$mode" != --yes ]; } || [ ! -f "$dump" ] || [ ! -f "$key" ]; then
  sed -n '2,5p' "$0" >&2
  exit 2
fi

COMPOSE=${COMPOSE:-docker compose -f docker-compose.yml -f docker-compose.prod.yml}
AGE=${AGE:-age}
psql() { $COMPOSE exec -T postgres psql -U mhc -v ON_ERROR_STOP=1 "$@"; }
restore_into() { $AGE -d -i "$key" <"$dump" | $COMPOSE exec -T postgres pg_restore -U mhc --exit-on-error "$@"; }

if [ "$mode" = --check ]; then
  scratch=mhc_restore_check
  psql -d postgres -qc "DROP DATABASE IF EXISTS $scratch" -c "CREATE DATABASE $scratch"
  trap 'psql -d postgres -qc "DROP DATABASE IF EXISTS $scratch" >/dev/null' EXIT
  restore_into -d "$scratch"
  psql -d "$scratch" -At -F ' ' -c "
    SELECT 'users', count(*) FROM users UNION ALL
    SELECT 'documents', count(*) FROM documents UNION ALL
    SELECT 'chunks', count(*) FROM chunks UNION ALL
    SELECT 'runs', count(*) FROM runs UNION ALL
    SELECT 'audit_log', count(*) FROM audit_log"
  echo "restore check passed"
else
  $COMPOSE stop api mcp
  restore_into -d mhc --clean --if-exists
  $COMPOSE start api mcp
  if [ -n "$files" ]; then
    $AGE -d -i "$key" <"$files" | $COMPOSE exec -T api tar xzf - -C /data
  fi
  echo "restored $dump"
fi
