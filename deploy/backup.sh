#!/usr/bin/env bash
# Encrypted backup of the database and the uploaded files, copied off the server.
# Settings (deploy/backup.env or the environment):
#   BACKUP_AGE_RECIPIENT  age public key; keep the private key somewhere that is not this server
#   BACKUP_REMOTE         rclone destination, e.g. "offsite:mhc-backups"
#   BACKUP_DIR (./backups), KEEP_DAYS (14, local copies only)
#   COMPOSE (the production files; a deployment with company sign-on adds docker-compose.sso.yml here)
# A SOPS store of secrets (deploy/secrets.sh vault-init) is copied too. It is encrypted to its own age recipients; the
# key that opens it is never part of a backup.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f deploy/backup.env ]; then set -a && . deploy/backup.env && set +a; fi
: "${BACKUP_AGE_RECIPIENT:?set BACKUP_AGE_RECIPIENT (age-keygen) in deploy/backup.env}"
: "${BACKUP_REMOTE:?set BACKUP_REMOTE (an rclone destination) in deploy/backup.env}"

COMPOSE=${COMPOSE:-docker compose -f docker-compose.yml -f docker-compose.prod.yml}
AGE=${AGE:-age}
RCLONE=${RCLONE:-rclone}
BACKUP_DIR=${BACKUP_DIR:-$PWD/backups}
KEEP_DAYS=${KEEP_DAYS:-14}

# Before anything is dumped: an age1pq1… key (what newer age-keygen makes by default) is unusable with the age of
# Ubuntu 24.04 and Debian 12.
if ! $AGE -r "$BACKUP_AGE_RECIPIENT" </dev/null >/dev/null; then
  echo "backup: age cannot encrypt to BACKUP_AGE_RECIPIENT. If it starts with age1pq1, make a new key with" \
    "'age-keygen -pq=false -o mhc-backup.key'." >&2
  exit 1
fi

umask 077
mkdir -p "$BACKUP_DIR"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
db="$BACKUP_DIR/db-$stamp.dump.age"
files="$BACKUP_DIR/files-$stamp.tgz.age"
trap 'rm -f "$db.partial" "$files.partial"' EXIT

$COMPOSE exec -T postgres pg_dump -U mhc -d mhc -Fc | $AGE -r "$BACKUP_AGE_RECIPIENT" >"$db.partial"
mv "$db.partial" "$db"
$COMPOSE exec -T api tar czf - -C /data . | $AGE -r "$BACKUP_AGE_RECIPIENT" >"$files.partial"
mv "$files.partial" "$files"

$RCLONE copy "$db" "$BACKUP_REMOTE"
$RCLONE copy "$files" "$BACKUP_REMOTE"
store=${SECRETS_STORE:-secrets.sops.json}
if [ -f "$store" ]; then
  cp "$store" "$BACKUP_DIR/secrets-$stamp.sops.json"
  $RCLONE copy "$BACKUP_DIR/secrets-$stamp.sops.json" "$BACKUP_REMOTE"
fi
find "$BACKUP_DIR" \( -name '*.age' -o -name 'secrets-*.sops.json' \) -mtime +"$KEEP_DAYS" -delete
echo "backup $stamp: $(wc -c <"$db" | tr -d ' ') bytes database, $(wc -c <"$files" | tr -d ' ') bytes files"
