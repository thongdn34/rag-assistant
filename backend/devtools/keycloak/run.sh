#!/usr/bin/env bash
# Company sign-on against a local Keycloak: builds the SSO images under this project's own tags, starts the
# stack with a fictional realm and the mock model, runs check.py and removes it all.
#
#   backend/devtools/keycloak/run.sh            run the checks, then remove containers and volumes
#   backend/devtools/keycloak/run.sh --keep     leave the stack up (prints how to sign in and remove it)
#
# Needs Docker Compose, uv and openssl. Nothing reaches a real identity provider or model.
set -euo pipefail

cd "$(dirname "$0")/../../.."
project="${KC_PROJECT:-mhc-sso-keycloak}"
app_port="${KC_APP_PORT:-18443}"
kc_port="${KC_PORT:-18080}"
[ "$project" != construction-agent-demo ] || { echo "Refusing to use the demo's project name." >&2; exit 2; }
keep=false
[ "${1:-}" != --keep ] || keep=true

work="$(mktemp -d)"
env_file="$work/keycloak.env"
(
  umask 077
  cat >"$env_file" <<ENV
DOMAIN=localhost:$app_port
APP_PORT=$app_port
KC_PORT=$kc_port
KC_IMAGE_PREFIX=$project
OIDC_TENANT_ID=11111111-1111-4111-8111-111111111111
OIDC_CLIENT_ID=mhc-portal
OIDC_CLIENT_SECRET=$(openssl rand -hex 24)
JWT_SECRET=$(openssl rand -hex 32)
KC_ADMIN_PASSWORD=$(openssl rand -hex 16)
KC_USER_PASSWORD=$(openssl rand -hex 16)
ENV
)

# Values already in the shell would win over the env file.
unset DOMAIN APP_PORT KC_PORT KC_IMAGE_PREFIX OIDC_TENANT_ID OIDC_CLIENT_ID OIDC_CLIENT_SECRET JWT_SECRET \
  KC_ADMIN_PASSWORD KC_USER_PASSWORD POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB PG_PRIMARY_VOLUME COMPOSE_FILE

compose=(docker compose -p "$project" --env-file "$env_file"
  -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.sso.yml
  -f backend/devtools/keycloak/compose.yml)

cleanup() {
  status=$?
  if $keep; then
    echo "Left running: https://localhost:$app_port (Keycloak http://localhost:$kc_port). Passwords: $env_file"
    echo "Remove it with: ${compose[*]} down -v"
  else
    "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
    rm -rf "$work"
  fi
  exit "$status"
}
trap cleanup EXIT

"${compose[@]}" build api web
"${compose[@]}" up -d --wait postgres
"${compose[@]}" up -d --no-deps mcp api keycloak

# Before any request: the model is the mock.
for service in api mcp; do
  provider="$("${compose[@]}" exec -T "$service" printenv LLM_PROVIDER)"
  [ "$provider" = mock ] || { echo "$service has LLM_PROVIDER=$provider, not mock." >&2; exit 2; }
  echo "$service: LLM_PROVIDER=$provider"
done

"${compose[@]}" up -d --no-deps --wait api
"${compose[@]}" up -d --no-deps idp-loopback web caddy
"${compose[@]}" exec -T api python -m scripts.seed

wait_for() {
  for _ in $(seq 1 90); do
    curl -skf -o /dev/null "$1" && return 0
    sleep 2
  done
  echo "No answer from $1" >&2
  return 1
}
wait_for "http://localhost:$kc_port/realms/mhc/.well-known/openid-configuration"
wait_for "https://localhost:$app_port/api/healthz"
wait_for "https://localhost:$app_port/login"
"${compose[@]}" cp caddy:/data/caddy/pki/authorities/local/root.crt "$work/root.crt"

value() { sed -n "s/^$1=//p" "$env_file"; }
(
  cd backend
  KC_APP_URL="https://localhost:$app_port" KC_URL="http://localhost:$kc_port" KC_CA="$work/root.crt" \
    KC_COMPOSE="${compose[*]}" KC_ROOT="$(dirname "$PWD")" \
    KC_ADMIN_PASSWORD="$(value KC_ADMIN_PASSWORD)" KC_USER_PASSWORD="$(value KC_USER_PASSWORD)" \
    OIDC_CLIENT_SECRET="$(value OIDC_CLIENT_SECRET)" \
    uv run python -m devtools.keycloak.check
)
