#!/usr/bin/env bash
# Move the application from the database superuser to a role that is not one (deploy/README.md section 4.1).
#   deploy/db-role.sh          create the role (APP_DB_USER, default mhc_app), hand it the database, set APP_DB_USER
#                              in .env and recreate mcp and api if they run
# Needs COMPOSE (deploy/backup.env or the environment) with the deployment's -f files. No password is read,
# printed or changed: the role takes over the superuser's, and the superuser keeps the local socket only.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f deploy/backup.env ]; then set -a && . deploy/backup.env && set +a; fi
[ $# -eq 0 ] || { sed -n '2,6p' "$0" >&2; exit 2; }
: "${COMPOSE:?set COMPOSE in deploy/backup.env, with the -f files of the deployment}"

role=${APP_DB_USER:-}
if [ -z "$role" ] && [ -f .env ]; then
  role=$(sed -nE "s/^APP_DB_USER=[\"']?([A-Za-z0-9_]*)[\"']?[[:space:]]*\$/\1/p" .env | tail -n 1)
fi
role=${role:-mhc_app}
case $role in
  *[!a-z0-9_]* | [0-9]*)
    echo "db-role: APP_DB_USER must be lower-case letters, digits and _" >&2
    exit 1
    ;;
esac

$COMPOSE up -d --no-deps --wait postgres
{
  printf "SET log_statement = 'none';\nSET mhc.app_role = '%s';\n" "$role"
  cat deploy/db_role.sql
} | $COMPOSE exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -q -v ON_ERROR_STOP=1'

temporary=.env.db-role.new
touch .env
cp -p .env "$temporary"
{ grep -v "^APP_DB_USER=" .env || true; } >"$temporary"
printf 'APP_DB_USER=%s\n' "$role" >>"$temporary"
mv -f "$temporary" .env
export APP_DB_USER=$role

running=$($COMPOSE ps --services --status running)
# mcp first, as everywhere: the api waits for it.
for service in mcp api; do
  if grep -qx "$service" <<<"$running"; then
    $COMPOSE up -d --no-deps --force-recreate --wait "$service"
  fi
done
echo "db-role: the application now connects as $role; the superuser has no password and cannot log in over the network"
