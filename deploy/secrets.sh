#!/usr/bin/env bash
# Secrets for docker-compose.secrets.yml (deploy/README.md section 7): one file per secret in SECRETS_DIR (default
# ./secrets). The files are the source, or they are rendered from an encrypted SOPS store (secrets.sops.json), which is
# then the only place a value is kept.
#   deploy/secrets.sh init                      create every file the overlay mounts; keeps what exists
#   deploy/secrets.sh vault-init [DIR]          make the store from the files in DIR (default SECRETS_DIR)
#   deploy/secrets.sh render                    write the files from the store (after a reboot or a restore)
#   deploy/secrets.sh list                      names, and whether each holds a value
#   deploy/secrets.sh set NAME [--no-restart]   value from stdin; recreates the services that read it
#   deploy/secrets.sh rotate NAME               postgres_password, erp_password, browser_service_key, admin_password
#   deploy/secrets.sh rotate-jwt [--emergency]  new signing key; --emergency refuses the old one and ends sessions
# set, rotate and rotate-jwt need COMPOSE (deploy/backup.env or the environment) with the deployment's -f files.
# No secret value is printed or passed as an argument to another program.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f deploy/backup.env ]; then set -a && . deploy/backup.env && set +a; fi

# Compose reads SECRETS_DIR from .env, so this reads it there too and hands the same one to the compose it runs.
if [ -z "${SECRETS_DIR:-}" ] && [ -f .env ]; then
  SECRETS_DIR=$(sed -nE "s/^SECRETS_DIR=[\"']?([^\"']*)[\"']?[[:space:]]*\$/\1/p" .env | tail -n 1)
fi
if [ -n "${SECRETS_DIR:-}" ]; then export SECRETS_DIR; fi
DIR=${SECRETS_DIR:-secrets}
STORE=${SECRETS_STORE:-secrets.sops.json}
SOPS=${SOPS:-sops}
NAMES="jwt_secret jwt_secret_previous jwt_secret_previous_expires_at anthropic_api_key admin_password \
alert_webhook_url langfuse_secret_key teams_app_password oidc_client_secret postgres_password erp_password \
browser_service_key"

usage() {
  sed -n '2,13p' "$0" >&2
  exit 2
}
fail() {
  echo "secrets: $*" >&2
  exit 1
}
random() { openssl rand -hex "$1"; }
generate() {
  case $1 in
    jwt_secret | browser_service_key) random 32 ;;
    postgres_password | admin_password) random 24 ;;
    erp_password) random 16 ;;
  esac
}
known() {
  case " $NAMES " in *" $1 "*) ;; *) fail "unknown secret '$1' (one of: $NAMES)" ;; esac
}
# Who mounts each file, in the order they are recreated.
readers() {
  case $1 in
    anthropic_api_key | alert_webhook_url) echo "mcp api" ;;
    admin_password | langfuse_secret_key | teams_app_password | oidc_client_secret) echo "api" ;;
    erp_password) echo "erp browser" ;;
    browser_service_key) echo "browser mcp" ;;
  esac
}

# The new content replaces the file in one step. Mode 0444: the containers run as other users and Compose ignores
# uid and mode on file secrets; the 0700 directory keeps other accounts of this host out.
write() {
  local temporary="$DIR/.$1.new"
  rm -f "$temporary"
  # Compose leaves a directory behind where a mounted file was missing.
  if [ -d "$DIR/$1" ]; then rmdir "$DIR/$1"; fi
  printf '%s' "$2" >"$temporary"
  chmod 444 "$temporary"
  mv -f "$temporary" "$DIR/$1"
}
directory() {
  (umask 077 && mkdir -p "$DIR")
  chmod 700 "$DIR"
}

has_store() { [ -f "$STORE" ]; }
decrypted() { "$SOPS" decrypt --input-type json --output-type json --extract "[\"$1\"]" "$STORE"; }
value_of() {
  if has_store; then decrypted "$1"; else cat "$DIR/$1" 2>/dev/null || true; fi
}
json_string() {
  local value=$1 backslash='\' quote='"'
  value=${value//"$backslash"/"$backslash$backslash"}
  value=${value//"$quote"/"$backslash$quote"}
  printf '"%s"' "$value"
}

# Every file from the store. All values are decrypted before the first file changes.
render() {
  has_store || fail "there is no store at $STORE (deploy/secrets.sh vault-init)"
  local name index=0 values=()
  for name in $NAMES; do
    values[index]=$(decrypted "$name") || fail "cannot decrypt $STORE (is the age key at hand?); no file changed"
    index=$((index + 1))
  done
  directory
  index=0
  for name in $NAMES; do
    write "$name" "${values[index]}"
    index=$((index + 1))
  done
}

# put NAME VALUE [NAME VALUE …]: with a store, one replacement of the store and then the files; else the files.
put() {
  if ! has_store; then
    directory
    while [ $# -gt 0 ]; do
      write "$1" "$2"
      shift 2
    done
    return
  fi
  local new="$STORE.new"
  rm -f "$new"
  (umask 077 && cp "$STORE" "$new")
  while [ $# -gt 0 ]; do
    json_string "$2" | "$SOPS" set --input-type json --output-type json --value-stdin "$new" "[\"$1\"]" || {
      rm -f "$new"
      fail "cannot write to $STORE; nothing changed"
    }
    shift 2
  done
  mv -f "$new" "$STORE"
  render
}

init() {
  has_store && fail "$STORE is the source of these files: deploy/secrets.sh render"
  directory
  local name created=0
  for name in $NAMES; do
    [ -f "$DIR/$name" ] && continue
    write "$name" "$(generate "$name")"
    created=$((created + 1))
  done
  echo "secrets: created $created file(s) in $DIR"
  report_env
}

report_env() {
  [ -f .env ] || return 0
  local set_in_env
  set_in_env=$(sed -nE 's/^(JWT_SECRET|ANTHROPIC_API_KEY|ADMIN_PASSWORD|ALERT_WEBHOOK_URL|LANGFUSE_SECRET_KEY|TEAMS_APP_PASSWORD|OIDC_CLIENT_SECRET|POSTGRES_PASSWORD|ERP_PASSWORD|BROWSER_SERVICE_KEY)=.+$/\1/p' .env |
    tr '\n' ' ')
  if [ -n "$set_in_env" ]; then
    echo "secrets: .env still sets: $set_in_env"
    echo "secrets: keep the values you want (deploy/secrets.sh set NAME; POSTGRES_PASSWORD always, when the database" \
      "already exists: its volume keeps that password), then delete those lines from .env."
  fi
}

vault_init() {
  local source=${1:-$DIR} name value json="" separator=""
  has_store && fail "$STORE exists already; it is not replaced"
  [ -z "${1:-}" ] || [ -d "$source" ] || fail "$source is not a directory"
  : "${SOPS_AGE_RECIPIENTS:?set SOPS_AGE_RECIPIENTS to the age public keys, comma separated: one for this server and a recovery key kept elsewhere}"
  for name in $NAMES; do
    if [ -f "$source/$name" ]; then value=$(cat "$source/$name"); else value=$(generate "$name"); fi
    json="$json$separator\"$name\": $(json_string "$value")"
    separator=", "
  done
  (umask 077 && printf '{%s}' "$json" |
    "$SOPS" encrypt --age "$SOPS_AGE_RECIPIENTS" --filename-override "$STORE" --input-type json \
      --output-type json /dev/stdin >"$STORE.new") || {
    rm -f "$STORE.new"
    fail "SOPS could not encrypt; check SOPS_AGE_RECIPIENTS"
  }
  # A store that cannot be opened with the key at hand is no use: find out before the plain files are given up.
  "$SOPS" decrypt --input-type json --output-type json "$STORE.new" >/dev/null || {
    rm -f "$STORE.new"
    fail "the store cannot be decrypted with the age key at hand (SOPS_AGE_KEY_FILE or SOPS_AGE_KEY)"
  }
  mv -f "$STORE.new" "$STORE"
  render
  echo "secrets: $STORE holds every secret; rendered into $DIR"
  case $SOPS_AGE_RECIPIENTS in
    *,*) ;;
    *) echo "secrets: only one recipient: losing that key loses every secret. Add a recovery key (README 7.4)." >&2 ;;
  esac
  if [ "$source" != "$DIR" ]; then echo "secrets: the plain files in $source are not needed any more"; fi
  report_env
}

list() {
  local name value
  for name in $NAMES; do
    value=$(value_of "$name") || fail "cannot read $name"
    if [ -n "$value" ]; then echo "$name set"; else echo "$name empty"; fi
  done
}

compose_with_secrets() {
  : "${COMPOSE:?set COMPOSE in deploy/backup.env, with docker-compose.secrets.yml among its -f files}"
  local config
  config=$($COMPOSE config)
  case $config in
    *JWT_SECRET_FILE*) ;;
    *) fail "COMPOSE does not mount the secret files (docker-compose.secrets.yml); nothing changed" ;;
  esac
}

# --force-recreate, because a running container keeps seeing the replaced file.
recreate() {
  local service
  for service in "$@"; do
    $COMPOSE up -d --no-deps --force-recreate --wait "$service" || fail "$service did not come back healthy. The new" \
      "value is stored; look at its logs, then run: \$COMPOSE up -d --no-deps --force-recreate $*"
  done
}

set_value() {
  local name=$1 restart=${2:-} value services
  known "$name"
  case $name in
    jwt_secret*) fail "the signing key is changed by: deploy/secrets.sh rotate-jwt" ;;
  esac
  [ -z "$restart" ] || [ "$restart" = --no-restart ] || usage
  if [ -t 0 ]; then
    read -rsp "$name: " value && echo >&2
  else
    value=$(cat)
  fi
  case $value in *[[:cntrl:]]*) fail "a secret is one line without control characters; nothing changed" ;; esac
  case $name in
    postgres_password | erp_password | browser_service_key)
      [ -n "$value" ] || fail "$name cannot be empty; nothing changed"
      ;;
  esac
  if [ "$name" = browser_service_key ] && [ "${#value}" -lt 32 ]; then
    fail "browser_service_key needs 32 characters or more; nothing changed"
  fi
  if [ "$name" = admin_password ] && [ -n "$value" ] && [ "${#value}" -lt 12 ]; then
    fail "admin_password needs 12 characters or more; nothing changed"
  fi
  services=$(readers "$name")
  if [ "$restart" != --no-restart ] && [ -n "$services" ]; then compose_with_secrets; fi
  put "$name" "$value"
  if [ "$name" = postgres_password ]; then
    echo "secrets: stored. This records the database's password, it does not change it (rotate postgres_password does)."
  elif [ "$restart" = --no-restart ]; then
    echo "secrets: $name stored; recreate to apply: $services"
  else
    # shellcheck disable=SC2086
    recreate $services
    echo "secrets: $name stored; recreated: $services"
  fi
}

# Run in the postgres container over its local socket, which asks for no password; the SQL comes on stdin.
in_postgres() {
  $COMPOSE exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -q -At -v ON_ERROR_STOP=1'
}

rotate_database_password() {
  local old new role
  echo "SELECT 1" | in_postgres >/dev/null || fail "the postgres service does not answer; nothing changed"
  # The role the application logs in as: that of deploy/db-role.sh when there is one (the superuser then has no
  # password and is to keep none), else the database's own user, which this session is.
  role=${APP_DB_USER:-}
  if [ -z "$role" ] && [ -f .env ]; then
    role=$(sed -nE "s/^APP_DB_USER=[\"']?([a-z0-9_]*)[\"']?[[:space:]]*\$/\1/p" .env | tail -n 1)
  fi
  case $role in *[!a-z0-9_]*) fail "APP_DB_USER must be lower-case letters, digits and _; nothing changed" ;; esac
  old=$(value_of postgres_password)
  new=$(random 24)
  put postgres_password "$new"
  # Stored first: if this stops half way, running the rotation again sets whatever it stores then. The server is told
  # not to log the statement, which carries the password.
  if ! printf "SET log_statement = 'none';\nSET log_min_error_statement = 'panic';\nALTER ROLE %s PASSWORD '%s';\n" \
    "${role:-CURRENT_USER}" "$new" | in_postgres; then
    put postgres_password "$old"
    fail "the database refused the new password; the stored one is the old one again"
  fi
  recreate mcp api
  echo "secrets: database password changed in Postgres and in the files; mcp and api recreated"
}

rotate() {
  local name=$1
  known "$name"
  case $name in
    jwt_secret*) fail "the signing key is changed by: deploy/secrets.sh rotate-jwt" ;;
    postgres_password | erp_password | browser_service_key | admin_password) ;;
    *) fail "$name is issued elsewhere: make a new one there, then deploy/secrets.sh set $name" ;;
  esac
  compose_with_secrets
  if [ "$name" = postgres_password ]; then
    rotate_database_password
    return
  fi
  put "$name" "$(generate "$name")"
  # shellcheck disable=SC2046
  recreate $(readers "$name")
  echo "secrets: $name replaced; recreated: $(readers "$name")"
  if [ "$name" = admin_password ]; then
    echo "secrets: read it from $DIR/admin_password. Admin tokens already issued last until they expire; after a" \
      "leak also run rotate-jwt --emergency."
  fi
}

rotate_jwt() {
  local emergency=$1 current previous expires now ttl
  compose_with_secrets
  current=$(value_of jwt_secret)
  if [ -z "$current" ]; then fail "jwt_secret is missing or empty (deploy/secrets.sh init)"; fi
  now=$(date +%s)
  if [ "$emergency" = yes ]; then
    put jwt_secret_previous "" jwt_secret_previous_expires_at "" jwt_secret "$(random 32)"
  else
    previous=$(value_of jwt_secret_previous)
    expires=$(value_of jwt_secret_previous_expires_at)
    # Equal keys: an earlier run stopped half way, so there is nothing to lose by writing again.
    if [ -n "$previous" ] && [ "$previous" != "$current" ] && [ "${expires:-0}" -gt "$now" ]; then
      fail "the last rotation's previous key is still accepted until $expires (epoch seconds); rotating again now" \
        "would sign out its users. Wait, or use --emergency. If the services were not recreated then, run:" \
        "\$COMPOSE up -d --no-deps --force-recreate mcp api"
    fi
    ttl=$($COMPOSE run --rm --no-deps -T api python -c \
      'from app.core.settings import get_settings as s; print(s().jwt_ttl_minutes)' </dev/null | tr -d '\r')
    case $ttl in
      '' | *[!0-9]*) fail "could not read JWT_TTL_MINUTES from the api; nothing changed" ;;
    esac
    put jwt_secret_previous "$current" jwt_secret_previous_expires_at "$((now + ttl * 60))" jwt_secret "$(random 32)"
  fi
  # mcp first: it must accept tokens signed with the new key before the api signs any.
  recreate mcp api
  if [ "$emergency" = yes ]; then
    # Company sign-on keeps web sessions in the database: a new key does not end them.
    $COMPOSE run --rm --no-deps -T api python -m scripts.manage_users revoke --all </dev/null
    echo "secrets: JWT key replaced; the old one is refused and every session is ended"
  else
    echo "secrets: JWT key replaced; the old one still verifies for $ttl minutes"
  fi
}

case "${1:-}:$#" in
  init:1) init ;;
  vault-init:1 | vault-init:2) vault_init "${2:-}" ;;
  render:1)
    render
    echo "secrets: rendered $STORE into $DIR"
    ;;
  list:1) list ;;
  set:2 | set:3) set_value "$2" "${3:-}" ;;
  rotate:2) rotate "$2" ;;
  rotate-jwt:1) rotate_jwt no ;;
  rotate-jwt:2)
    [ "$2" = --emergency ] || usage
    rotate_jwt yes
    ;;
  *) usage ;;
esac
