#!/usr/bin/env bash
# The streaming replica of docker-compose.ha.yml (docs/operations/postgres-ha.md).
#   deploy/ha.sh init                   copy the primary into an empty replica and start it
#   deploy/ha.sh init --rebuild --yes   the same after deleting what the replica volume holds (the old primary)
#   deploy/ha.sh status                 exit 0 only when the replica streams and is not far behind
#   deploy/ha.sh promote                move the application to the replica's copy (planned: the primary answers)
#   deploy/ha.sh promote --force        also when the replica is behind or the primary is gone: what it lacks is lost
# Needs COMPOSE (deploy/backup.env or the environment) with the deployment's -f files and docker-compose.ha.yml.
# HA_MAX_LAG_BYTES (16 MB): how far behind `status` still calls in step.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f deploy/backup.env ]; then set -a && . deploy/backup.env && set +a; fi

SLOT=ha_replica
MAX_LAG=${HA_MAX_LAG_BYTES:-16777216}

usage() {
  sed -n '2,9p' "$0" >&2
  exit 2
}
fail() {
  echo "ha: $*" >&2
  exit 1
}

# SQL on stdin, over the container's local socket (no password).
psql_in() {
  $COMPOSE exec -T "$1" sh -c 'psql -U "$POSTGRES_USER" -d postgres -q -At -F " " -v ON_ERROR_STOP=1'
}
primary_sql() { echo "$1" | psql_in postgres; }
replica_sql() { echo "$1" | psql_in postgres-replica; }
primary_up() { $COMPOSE exec -T postgres sh -c 'pg_isready -q -U "$POSTGRES_USER"' >/dev/null 2>&1; }
standby() { [ "$(replica_sql "SELECT pg_is_in_recovery()" 2>/dev/null)" = t ]; }

# The value compose uses for NAME: the environment, then the last line of .env, then the default.
setting() {
  local value=${!1:-}
  if [ -z "$value" ] && [ -f .env ]; then
    value=$(sed -nE "s/^$1=[\"']?([A-Za-z0-9_-]*)[\"']?[[:space:]]*\$/\1/p" .env | tail -n 1)
  fi
  echo "${value:-$2}"
}
volumes() {
  primary_volume=$(setting PG_PRIMARY_VOLUME pg_data)
  replica_volume=$(setting PG_REPLICA_VOLUME pg_replica_data)
  [ "$primary_volume" != "$replica_volume" ] ||
    fail "PG_PRIMARY_VOLUME and PG_REPLICA_VOLUME are both $primary_volume; correct .env"
}
set_env() {
  local temporary=.env.ha.new
  touch .env
  cp -p .env "$temporary"
  { grep -v "^$1=" .env || true; } >"$temporary"
  printf '%s=%s\n' "$1" "$2" >>"$temporary"
  mv -f "$temporary" .env
}

require_overlay() {
  : "${COMPOSE:?set COMPOSE in deploy/backup.env, with docker-compose.ha.yml among its -f files}"
  local services
  services=$($COMPOSE config --services)
  grep -qx postgres-replica <<<"$services" || fail "COMPOSE does not include docker-compose.ha.yml"
  volumes
}

last_replayed() { replica_sql "SELECT COALESCE(pg_last_xact_replay_timestamp()::text, 'none replayed since the replica started')"; }

status() {
  local row state lag slot
  row=$(primary_sql "SELECT COALESCE(r.state, 'absent'), COALESCE(pg_wal_lsn_diff(pg_current_wal_lsn(), r.replay_lsn), -1)::bigint, COALESCE((SELECT wal_status FROM pg_replication_slots WHERE slot_name = '$SLOT'), 'missing') FROM (VALUES (1)) AS one LEFT JOIN pg_stat_replication AS r ON r.application_name = 'replica'") || {
    echo "ha: the primary does not answer" >&2
    return 1
  }
  read -r state lag slot <<<"$row"
  if [ "$state" = streaming ] && [ "$lag" -ge 0 ] && [ "$lag" -le "$MAX_LAG" ] && standby; then
    echo "ha: replica streaming, $lag bytes behind, slot $slot"
    return 0
  fi
  echo "ha: replica NOT in step (state $state, $lag bytes behind, slot $slot)" >&2
  return 1
}

init() {
  local rebuild=$1 password attempt
  require_overlay
  # Applies the overlay's settings to the primary; Postgres restarts once if they changed.
  $COMPOSE up -d --no-deps --wait postgres
  primary_sql "SELECT 1" >/dev/null || fail "the primary does not answer"
  if [ "$rebuild" != yes ]; then
    $COMPOSE run --rm --no-deps -T --entrypoint sh postgres-replica -c '[ -z "$(ls -A "$PGDATA")" ]' </dev/null ||
      fail "the volume $replica_volume is not empty: it holds a replica, or after a failover the old primary. Check" \
        "that you do not need it, then: deploy/ha.sh init --rebuild --yes"
  fi
  $COMPOSE rm -sf postgres-replica
  password=$(openssl rand -hex 24)
  # The server is told not to log the statement, which carries the password.
  printf '%s\n' \
    "SET log_statement = 'none';" \
    "SET log_min_error_statement = 'panic';" \
    "SELECT 'CREATE ROLE replicator' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'replicator') \\gexec" \
    "ALTER ROLE replicator WITH LOGIN REPLICATION PASSWORD '$password';" \
    "SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE slot_name = '$SLOT';" \
    "SELECT pg_create_physical_replication_slot('$SLOT');" | psql_in postgres >/dev/null
  # The image's pg_hba.conf has no line for replication connections from another container.
  $COMPOSE exec -T postgres sh -c 'line="host replication replicator samenet scram-sha-256"
    grep -qxF "$line" "$PGDATA/pg_hba.conf" || printf "%s\n" "$line" >>"$PGDATA/pg_hba.conf"'
  primary_sql "SELECT pg_reload_conf()" >/dev/null
  printf '%s\n' "$password" | $COMPOSE run --rm --no-deps -T --entrypoint bash postgres-replica -euc '
    read -r password
    umask 077
    printf "postgres:5432:*:replicator:%s\n" "$password" >/replication/pgpass
    chown postgres:postgres /replication /replication/pgpass
    find "$PGDATA" -mindepth 1 -delete
    chown postgres:postgres "$PGDATA"
    chmod 700 "$PGDATA"
    gosu postgres pg_basebackup -D "$PGDATA" -X stream -S ha_replica -R --checkpoint=fast \
      -d "host=postgres port=5432 user=replicator passfile=/replication/pgpass application_name=replica"'
  $COMPOSE up -d --no-deps --wait postgres-replica
  for attempt in $(seq 30); do
    if status 2>/dev/null; then return 0; fi
    sleep 1
  done
  status
}

promote() {
  local force=$1 alive=no target attempt
  require_overlay
  standby || fail "the replica is not running as a standby; nothing changed"
  if primary_up; then alive=yes; fi
  if [ "$force" != yes ]; then
    if [ "$alive" = yes ]; then
      status || fail "the replica is behind; nothing changed (--force loses what it lacks)"
    else
      # It may only be restarting, and what the replica lacks cannot be known without it.
      fail "the primary does not answer; nothing changed. Try to start it first (\$COMPOSE up -d postgres). If it is" \
        "gone: deploy/ha.sh promote --force. Last transaction on the replica: $(last_replayed)"
    fi
  fi
  # No writes from the application while the database changes.
  $COMPOSE stop api mcp
  if [ "$alive" = yes ]; then
    target=$(primary_sql "SELECT pg_current_wal_lsn()")
    for attempt in $(seq 60); do
      [ "$(replica_sql "SELECT pg_last_wal_replay_lsn() >= '$target'")" != t ] || break
      if [ "$attempt" = 60 ] && [ "$force" != yes ]; then
        $COMPOSE start api mcp
        fail "the replica did not catch up within a minute; nothing changed"
      fi
      sleep 1
    done
  else
    echo "ha: the primary does not answer. Last transaction on the replica: $(last_replayed). Later ones are lost."
  fi
  # Removed, not only stopped: `restart: always` would start a stopped container again with the host.
  $COMPOSE rm -sf postgres
  if [ "$(replica_sql "SELECT pg_promote(true, 60)")" != t ]; then
    $COMPOSE up -d --no-deps postgres
    $COMPOSE start api mcp
    fail "the replica was not promoted; the old primary is started again"
  fi
  # From here `$COMPOSE up -d` finishes the job, should this script be stopped.
  set_env PG_PRIMARY_VOLUME "$replica_volume"
  set_env PG_REPLICA_VOLUME "$primary_volume"
  export PG_PRIMARY_VOLUME=$replica_volume PG_REPLICA_VOLUME=$primary_volume
  echo "ha: promoted; .env now has PG_PRIMARY_VOLUME=$PG_PRIMARY_VOLUME"
  $COMPOSE rm -sf postgres-replica
  $COMPOSE up -d --no-deps --wait postgres
  $COMPOSE up -d --no-deps --wait mcp
  $COMPOSE up -d --no-deps --wait api
  echo "ha: the application runs on $PG_PRIMARY_VOLUME. There is no replica now: the old primary's data is still in" \
    "$PG_REPLICA_VOLUME. When you do not need it: deploy/ha.sh init --rebuild --yes"
}

case "${1:-}:$#:${2:-}${3:-}" in
  init:1:) init no ;;
  init:3:--rebuild--yes) init yes ;;
  status:1:)
    require_overlay
    status
    ;;
  promote:1:) promote no ;;
  promote:2:--force) promote yes ;;
  *) usage ;;
esac
