# Deploying to a single VPS

The demo runs as one Docker Compose stack behind Caddy (automatic HTTPS). `docker-compose.prod.yml` overrides the dev
stack: only Caddy publishes ports (80/443), every service restarts `always`, the agent uses the real model
(`LLM_PROVIDER=anthropic`) and the web is built for `https://$DOMAIN/api`. Caddy (`deploy/Caddyfile`) strips the `/api`
prefix before proxying to the api, so FastAPI needs no `root_path`; SSE is flushed immediately (`flush_interval -1`)
and web and api share one origin (no CORS preflight in the browser).

```
Internet ──443──▶ caddy ──/api/*──▶ api:8000 ──▶ mcp:8100, embedder:8200, postgres:5432
                        └──/*─────▶ web:3000
```

## 1. Server

- Ubuntu 24.04 or Debian 12, **4 vCPU / 8 GB RAM** minimum (bge-m3 on CPU needs ~2.5 GB), 30 GB disk.
- Install Docker Engine + the Compose plugin:

  ```bash
  curl -fsSL https://get.docker.com | sh
  sudo usermod -aG docker "$USER"   # log out and back in
  docker compose version            # v2.24+ (the override uses `!reset`)
  ```

- Firewall: allow 22, 80 and 443 only (`sudo ufw allow OpenSSH && sudo ufw allow 80,443/tcp && sudo ufw allow 443/udp && sudo ufw enable`).

## 2. DNS

Create an `A` (and `AAAA` if you have IPv6) record for your hostname, e.g. `agent.example.com`, pointing at the VPS.
Caddy requests the certificate on first start, so the record must resolve before step 4.

## 3. Configuration

```bash
git clone <your fork> construction-agent-demo && cd construction-agent-demo
cp .env.example .env
```

Edit `.env`:

| Variable | Value |
|---|---|
| `DOMAIN` | `agent.example.com` |
| `JWT_SECRET` | `openssl rand -hex 32` |
| `POSTGRES_PASSWORD` | a strong random password (set it **before** the first start: it initializes the volume) |
| `ANTHROPIC_API_KEY` | your key (server-side only; never a `NEXT_PUBLIC_*` variable) |
| `LLM_MODEL` / `LLM_LIGHT_MODEL` | optional overrides |

`DATABASE_URL`, `EMBEDDER_URL`, `MCP_BASE_URL` and `DATA_DIR` are set by compose for the containers; leave the host
defaults alone. `chmod 600 .env`.

## 4. Start and seed

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.prod.yml ps        # wait for healthy
make seed                                                                 # users, HR/project data, documents
```

The first start downloads bge-m3 (~2.3 GB) into the `hf_cache` volume; the embedder is healthy only after that.
Open `https://$DOMAIN`, log in as one of the demo users. Tip: `alias dcp='docker compose -f docker-compose.yml -f docker-compose.prod.yml'`.

Smoke test: `curl -fsS https://$DOMAIN/api/healthz` → `{"status":"ok"}`; then the golden set against the live stack
(costs a few cents with the real model):

```bash
cd backend && uv run python -m scripts.run_evals --base-url https://$DOMAIN/api --out-dir /tmp/eval
```

## 5. Updates

```bash
git pull
dcp up -d --build          # migrations run automatically when the api starts (alembic upgrade head)
docker image prune -f
```

## 6. Backups

All state lives in named volumes: `pg_data` (database), `app_data` (uploads, page images), `caddy_data`
(certificates), `hf_cache` (model, re-downloadable). Back up the database daily and copy it off the server:

```bash
# logical dump (consistent, restorable on any Postgres 17 + pgvector)
dcp exec -T postgres pg_dump -U mhc -d mhc -Fc > backups/mhc-$(date +%F).dump
# uploaded files
docker run --rm -v construction-agent-demo_app_data:/data -v "$PWD/backups":/out alpine \
  tar czf /out/app_data-$(date +%F).tgz -C /data .
```

Restore: `dcp exec -T postgres pg_restore -U mhc -d mhc --clean --if-exists < backups/mhc-YYYY-MM-DD.dump` and untar
the `app_data` archive into the volume. Example cron (`crontab -e`):
`15 2 * * * cd /srv/construction-agent-demo && dcp exec -T postgres pg_dump -U mhc -d mhc -Fc > backups/mhc-$(date +\%F).dump`
(define `dcp` inside the cron command or use the full `docker compose -f … -f …` form).

## 7. Rotating the JWT secret

User tokens (8 h) and the 60 s service tokens between api and mcp are signed with `JWT_SECRET`. To rotate:

1. Put a new value in `.env` (`openssl rand -hex 32`).
2. `dcp up -d api mcp` — both processes must get the same secret, so restart them together.
3. Every existing session is invalid: users simply log in again. Runs waiting for approval stay resumable (approvals
   are tied to the run, not to the old token).

Rotate immediately if the secret may have leaked, and whenever someone with server access leaves.

## 8. Operations

- Logs: `dcp logs -f api mcp caddy` (JSON). Audit trail and costs: the **Quản trị** pages (`minh.le`).
- Monthly token budgets per department are in `departments.monthly_token_budget` (seeded); runs over budget end with
  `run.failed` instead of calling the model.
- Reset the demo data: `make reset-demo` (deletes all runs, learning, audit and uploads, then re-seeds).
- Not covered here (out of scope for the demo): SSO (the login is a demo user picker — put the site behind your
  identity-aware proxy or VPN before exposing real data), off-site backup rotation, monitoring/alerting.
