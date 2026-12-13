#!/usr/bin/env bash
# Run once a night (cron): check the day's runs, back up, delete what retention no longer keeps, then put the demo
# back to its seed data.
# The trace report (backend/scripts/trace_eval.py) comes first: retention and the reset delete the runs and audit
# rows it reads. A failed check or a failed report is posted like any other problem and stops neither of the rest.
# Retention (backend/scripts/retention.py; every period is off unless set) runs only after a backup, also with
# NIGHTLY_RESET=false.
# NIGHTLY_RESET=false (deploy/backup.env or the environment) keeps the data; on a public demo that is reported
# as a failure every night.
# A deployment with docker-compose.ha.yml in COMPOSE also checks its replica (deploy/ha.sh status).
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
trace=0
in_api python -m scripts.trace_eval report --since "${TRACE_SINCE:-26h}" || trace=$?
case $trace in
  0) ;;
  1) problems="$problems A check on the stored runs failed (see the trace report in /data/evals)." ;;
  *) problems="$problems The trace report could not be made." ;;
esac

backup_ok=true
if ! deploy/backup.sh; then
  backup_ok=false
  problems="$problems the backup failed."
fi

# Nothing is deleted by age while the night's copy is missing: it can be done tomorrow, not undone.
if [ "$backup_ok" != true ]; then
  problems="$problems Retention was not run."
elif ! in_api python -m scripts.retention --yes; then
  problems="$problems The retention job failed."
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

# Last, after the reset has written through to it. Only a deployment with docker-compose.ha.yml has a replica.
case $COMPOSE in
  *docker-compose.ha.yml*)
    deploy/ha.sh status || problems="$problems The Postgres replica is not in step (deploy/ha.sh status)."
    ;;
esac

if [ -n "$problems" ]; then
  problems=${problems# }
  echo "nightly: $problems" >&2
  in_api python -m scripts.send_alert "MHC demo nightly job: $problems" || echo "nightly: alert not sent" >&2
  exit 1
fi
