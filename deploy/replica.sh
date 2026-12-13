#!/usr/bin/env bash
# Entrypoint of postgres-replica (docker-compose.ha.yml). It starts a standby and nothing else: an empty directory
# would become a second, empty database, and a directory that is not a standby (the old primary after a failover, or
# a promoted replica) would become a second primary.
set -eu
data=${PGDATA:-/var/lib/postgresql/data}
if [ ! -s "$data/PG_VERSION" ]; then
  echo "replica: not set up yet (deploy/ha.sh init)"
  exec sleep infinity
fi
if [ ! -f "$data/standby.signal" ]; then
  echo "replica: this data directory is not a standby and is left alone (deploy/ha.sh init --rebuild --yes replaces it)"
  exec sleep infinity
fi
exec docker-entrypoint.sh postgres
