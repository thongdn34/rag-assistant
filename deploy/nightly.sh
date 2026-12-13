#!/usr/bin/env bash
# Run once a night (cron): back up, then put the demo back to its seed data.
# NIGHTLY_RESET=false (deploy/backup.env or the environment) keeps the data; on a public demo that is reported
# as a failure every night.
# When the backup fails, a public demo (PUBLIC_DEMO=true) is still reset, because its visitors are told the data
# is deleted every night; any other deployment keeps its data. A failure is posted to ALERT_WEBHOOK_URL and the
# script exits non-zero. api and mcp are stopped during the reset, and so is the ERP stand-in, which keeps what
# was entered in memory only: stopping it clears that.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f deploy/backup.env ]; then set -a && . deploy/backup.env && set +a; fi
COMPOSE=${COMPOSE:-docker compose -f docker-compose.yml -f docker-compose.prod.yml}
export COMPOSE

# A one-off api container: works while the api is stopped or unhealthy.
in_api() { $COMPOSE run --rm --no-deps -T api "$@" </dev/null; }
public_demo() {
  [ "$(in_api python -c 'from app.core.settings import get_settings as s; print(s().public_demo)')" = True ]
}

problems=""
backup_ok=true
if ! deploy/backup.sh; then
  backup_ok=false
  problems="the backup failed."
fi

if [ "${NIGHTLY_RESET:-true}" = true ]; then
  if [ "$backup_ok" = true ] || public_demo; then
    trap '$COMPOSE start erp api mcp' EXIT
    if $COMPOSE stop api mcp erp && in_api python -m scripts.reset_demo --yes; then
      [ "$backup_ok" = true ] || problems="$problems The public demo was reset without a new backup."
    else
      problems="$problems The demo reset failed."
    fi
    $COMPOSE start erp api mcp || problems="$problems erp, api and mcp did not start again."
    trap - EXIT
  else
    problems="$problems No reset: the data is kept."
  fi
elif public_demo; then
  # The setting is honoured, but the portal tells visitors their data is deleted every night.
  problems="$problems This is a public demo but NIGHTLY_RESET is off: visitor data is not deleted."
fi

if [ -n "$problems" ]; then
  problems=${problems# }
  echo "nightly: $problems" >&2
  in_api python -m scripts.send_alert "MHC demo nightly job: $problems" || echo "nightly: alert not sent" >&2
  exit 1
fi
