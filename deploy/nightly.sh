#!/usr/bin/env bash
# Run once a night (cron): back up, then put the public demo back to its seed data.
# NIGHTLY_RESET=false keeps the data. A failed backup stops the script, so nothing is deleted without a copy.
set -euo pipefail
cd "$(dirname "$0")/.."
COMPOSE=${COMPOSE:-docker compose -f docker-compose.yml -f docker-compose.prod.yml}
export COMPOSE

deploy/backup.sh
if [ "${NIGHTLY_RESET:-true}" = true ]; then
  $COMPOSE exec -T api python -m scripts.reset_demo --yes
fi
