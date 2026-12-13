#!/usr/bin/env bash
# Secret files for docker-compose.secrets.yml (deploy/README.md section 7).
#   deploy/secrets.sh init                     create ./secrets with every file the overlay mounts; keeps what exists
#   deploy/secrets.sh rotate-jwt               new signing key; the old one still verifies for one token lifetime
#   deploy/secrets.sh rotate-jwt --emergency   new signing key; the old one is refused: everybody signs in again
# Put values into the files yourself (printf '%s' "$value" >secrets/x.new && mv secrets/x.new secrets/x), then recreate
# the services that mount them. No secret value is printed.
# rotate-jwt needs COMPOSE (deploy/backup.env or the environment) with the deployment's -f files.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f deploy/backup.env ]; then set -a && . deploy/backup.env && set +a; fi

DIR=secrets
usage() {
  sed -n '2,8p' "$0" >&2
  exit 2
}
random() { openssl rand -hex "$1"; }
# The new content replaces the file in one step. Mode 0444: the containers run as other users and Compose ignores
# uid and mode on file secrets; the 0700 directory keeps other accounts of this host out.
write() {
  local temporary="$DIR/.$1.new"
  rm -f "$temporary"
  printf '%s' "$2" >"$temporary"
  chmod 444 "$temporary"
  mv -f "$temporary" "$DIR/$1"
}
value_of() { cat "$DIR/$1" 2>/dev/null || true; }

init() {
  umask 077
  mkdir -p "$DIR"
  chmod 700 "$DIR"
  local name created=0
  for name in jwt_secret jwt_secret_previous jwt_secret_previous_expires_at anthropic_api_key admin_password \
    alert_webhook_url langfuse_secret_key teams_app_password oidc_client_secret postgres_password erp_password \
    browser_service_key; do
    [ -e "$DIR/$name" ] && continue
    case $name in
      jwt_secret | browser_service_key) write "$name" "$(random 32)" ;;
      postgres_password | admin_password) write "$name" "$(random 24)" ;;
      erp_password) write "$name" "$(random 16)" ;;
      *) write "$name" "" ;;
    esac
    created=$((created + 1))
  done
  echo "secrets: created $created file(s) in ./$DIR"
  if [ -f .env ]; then
    local set_in_env
    set_in_env=$(sed -nE 's/^(JWT_SECRET|ANTHROPIC_API_KEY|ADMIN_PASSWORD|ALERT_WEBHOOK_URL|LANGFUSE_SECRET_KEY|TEAMS_APP_PASSWORD|OIDC_CLIENT_SECRET|POSTGRES_PASSWORD|ERP_PASSWORD|BROWSER_SERVICE_KEY)=.+$/\1/p' .env |
      tr '\n' ' ')
    if [ -n "$set_in_env" ]; then
      echo "secrets: .env still sets: $set_in_env"
      echo "secrets: copy the values you want to keep into ./$DIR (POSTGRES_PASSWORD always, when the database" \
        "already exists: its volume keeps that password), then delete those lines from .env."
    fi
  fi
}

recreate() {
  # mcp first: it must accept tokens signed with the new key before the api signs any. --force-recreate, because a
  # running container keeps seeing the replaced file.
  $COMPOSE up -d --no-deps --force-recreate --wait mcp
  $COMPOSE up -d --no-deps --force-recreate --wait api
}

rotate_jwt() {
  local emergency=$1 current previous expires now ttl config
  : "${COMPOSE:?set COMPOSE in deploy/backup.env, with docker-compose.secrets.yml as its last -f file}"
  config=$($COMPOSE config)
  case $config in
    *JWT_SECRET_FILE*) ;;
    *)
      echo "secrets: COMPOSE does not mount the secret files (docker-compose.secrets.yml); nothing changed" >&2
      exit 1
      ;;
  esac
  current=$(value_of jwt_secret)
  if [ -z "$current" ]; then
    echo "secrets: ./$DIR/jwt_secret is missing or empty (deploy/secrets.sh init)" >&2
    exit 1
  fi
  now=$(date +%s)
  if [ "$emergency" = yes ]; then
    write jwt_secret_previous ""
    write jwt_secret_previous_expires_at ""
    write jwt_secret "$(random 32)"
  else
    previous=$(value_of jwt_secret_previous)
    expires=$(value_of jwt_secret_previous_expires_at)
    # Equal keys: an earlier run stopped half way, so there is nothing to lose by writing again.
    if [ -n "$previous" ] && [ "$previous" != "$current" ] && [ "${expires:-0}" -gt "$now" ]; then
      echo "secrets: the last rotation's previous key is still accepted until $expires (epoch seconds); rotating" \
        "again now would sign out its users. Wait, or use --emergency. If the services were not recreated then," \
        "run: \$COMPOSE up -d --no-deps --force-recreate mcp api" >&2
      exit 1
    fi
    ttl=$($COMPOSE run --rm --no-deps -T api python -c \
      'from app.core.settings import get_settings as s; print(s().jwt_ttl_minutes)' </dev/null | tr -d '\r')
    case $ttl in
      '' | *[!0-9]*)
        echo "secrets: could not read JWT_TTL_MINUTES from the api; nothing changed" >&2
        exit 1
        ;;
    esac
    write jwt_secret_previous "$current"
    write jwt_secret_previous_expires_at "$((now + ttl * 60))"
    write jwt_secret "$(random 32)"
  fi
  recreate
  if [ "$emergency" = yes ]; then
    # Company sign-on keeps web sessions in the database: a new key does not end them.
    $COMPOSE run --rm --no-deps -T api python -m scripts.manage_users revoke --all </dev/null
    echo "secrets: JWT key replaced; the old one is refused and every session is ended"
  else
    echo "secrets: JWT key replaced; the old one still verifies for $ttl minutes"
  fi
}

case "${1:-} ${2:-}" in
  "init ") init ;;
  "rotate-jwt ") rotate_jwt no ;;
  "rotate-jwt --emergency") rotate_jwt yes ;;
  *) usage ;;
esac
