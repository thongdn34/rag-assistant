#!/usr/bin/env bash
# Restore a backup made by deploy/backup.sh.
#   deploy/restore.sh --check db-….dump.age KEY [files-….tgz.age]   restore into a scratch database, count rows, drop it
#   deploy/restore.sh --yes   db-….dump.age KEY [files-….tgz.age]   replace the live database (and put the files back)
# KEY is the age identity file (the private key). Paths are relative to the repository root.
# --check needs only a running postgres service; it uses no production settings. --yes reads COMPOSE (and the rest)
# from deploy/backup.env, like the nightly job, so it uses the same compose files as the deployment.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:-}
dump=${2:-}
key=${3:-}
files=${4:-}
if { [ "$mode" != --check ] && [ "$mode" != --yes ]; } || [ ! -f "$dump" ] || [ ! -f "$key" ] ||
  { [ -n "$files" ] && [ ! -f "$files" ]; }; then
  sed -n '2,7p' "$0" >&2
  exit 2
fi

if [ "$mode" = --check ]; then
  COMPOSE=${COMPOSE:-docker compose}
  scratch=mhc_restore_check
else
  if [ -f deploy/backup.env ]; then set -a && . deploy/backup.env && set +a; fi
  COMPOSE=${COMPOSE:-docker compose -f docker-compose.yml -f docker-compose.prod.yml}
  scratch=mhc_restore
fi
AGE=${AGE:-age}
# The application's own database role (deploy/db-role.sh), if this deployment has one.
role=${APP_DB_USER:-}
if [ -z "$role" ] && [ -f .env ]; then
  role=$(sed -nE "s/^APP_DB_USER=[\"']?([a-z0-9_]*)[\"']?[[:space:]]*\$/\1/p" .env | tail -n 1)
fi
psql() {
  $COMPOSE exec -T -e PGOPTIONS=--client-min-messages=warning postgres psql -U mhc -v ON_ERROR_STOP=1 "$@"
}

# Read both archives to the end before anything changes: a wrong key or a cut-off file stops here.
$AGE -d -i "$key" <"$dump" >/dev/null
if [ -n "$files" ]; then
  $AGE -d -i "$key" <"$files" | tar tzf - >/dev/null
fi

# The dump always goes into a new, empty database. That also restores a backup from before a schema upgrade
# (the api migrates it on start), and a failure leaves the live database as it was.
stopped=false
cleanup() {
  if [ "$stopped" = true ]; then $COMPOSE start api mcp || echo "api and mcp did not start" >&2; fi
  psql -d postgres -qc "DROP DATABASE IF EXISTS $scratch WITH (FORCE)" >/dev/null || true
}
psql -d postgres -qc "DROP DATABASE IF EXISTS $scratch WITH (FORCE)" -c "CREATE DATABASE $scratch"
trap cleanup EXIT
# Without owners, so a dump also restores where its roles do not exist.
$AGE -d -i "$key" <"$dump" | $COMPOSE exec -T postgres pg_restore -U mhc --exit-on-error --no-owner -d "$scratch"

if [ "$mode" = --check ]; then
  psql -d "$scratch" -At -F ' ' -c "
    SELECT 'users', count(*) FROM users UNION ALL
    SELECT 'documents', count(*) FROM documents UNION ALL
    SELECT 'chunks', count(*) FROM chunks UNION ALL
    SELECT 'runs', count(*) FROM runs UNION ALL
    SELECT 'audit_log', count(*) FROM audit_log"
  echo "restore check passed"
else
  # Everything restored belongs to the superuser; hand it to the application's role before it goes live.
  if [ -n "$role" ]; then
    { printf "SET mhc.app_role = '%s';\n" "$role" && cat deploy/db_role.sql; } | psql -d "$scratch" -q
  fi
  stopped=true
  $COMPOSE stop api mcp
  # The backup predates any account disabled since it was made: note who is disabled now, before that is lost.
  disabled=$(psql -d mhc -At -c "SELECT username FROM users WHERE disabled_at IS NOT NULL ORDER BY 1") ||
    disabled="(the live database could not be read)"
  if [ -n "$files" ]; then
    $AGE -d -i "$key" <"$files" | $COMPOSE run --rm --no-deps -T api tar xzf - -C /data
  fi
  # Swap the databases in one transaction: there is always a complete "mhc".
  psql -d postgres -qc "DROP DATABASE IF EXISTS mhc_previous WITH (FORCE)"
  psql -d postgres -1 -q -o /dev/null \
    -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN ('mhc', '$scratch')" \
    -c "ALTER DATABASE mhc RENAME TO mhc_previous" \
    -c "ALTER DATABASE $scratch RENAME TO mhc"
  psql -d postgres -qc "DROP DATABASE mhc_previous WITH (FORCE)"
  # The backup also brings back its web sessions and what Teams relies on. End them before anything serves, on a
  # schema brought up to date first (the api would do that only on start). If that fails, nothing is started.
  stopped=false
  if ! $COMPOSE run --rm --no-deps -T api \
    sh -c 'alembic upgrade head && python -m scripts.manage_users revoke --all' </dev/null; then
    echo "restored $dump, but sign-ins from the backup were NOT ended, so api and mcp stay stopped." >&2
    echo "Run 'python -m scripts.manage_users revoke --all' in an api container, then start api and mcp." >&2
    exit 1
  fi
  $COMPOSE start api mcp
  echo "restored $dump; check that api and mcp become healthy"
  echo "Accounts disabled after this backup was made are enabled again (deploy/README.md section 6)."
  if [ -n "$disabled" ]; then
    echo "Disabled before the restore; disable each one again that 'manage_users list' shows as enabled:"
    echo "$disabled"
  fi
fi
