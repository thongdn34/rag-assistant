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
- SSH keys only: after checking that your key works, set `PasswordAuthentication no` and `PermitRootLogin no` in
  `/etc/ssh/sshd_config.d/hardening.conf`, then `sudo systemctl reload ssh` (keep the session open and test a new one).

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
| `ADMIN_PASSWORD` | at least 12 characters (`openssl rand -base64 18`); unset = the admin account cannot log in |
| `DAILY_TOKEN_BUDGET` | model tokens a day across all users, default 500000 in production |
| `ALERT_WEBHOOK_URL` | optional: receives the 50/80/100 % budget alerts (Slack-compatible `{"text": …}`) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | optional tracing; content is redacted unless `LANGFUSE_CAPTURE_CONTENT=true` |

The production override runs a **public demo** (`PUBLIC_DEMO=true`): engineer and HR accounts are one click, admin
needs the password, uploads are limited (5 MB, 10 pages, 20 documents) and the interactive API docs are off.

**Cap the spend at the source too:** in the Anthropic console, give this deployment its own workspace and key and set
a monthly spend limit and email alerts on it. The daily token budget is the app's brake; the console limit is the one
that still holds if the app is wrong or the key leaks.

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
(about $1 with the real model, and about 360k tokens of the day's budget):

```bash
cd backend && ADMIN_PASSWORD=… uv run python -m scripts.run_evals --base-url https://$DOMAIN/api --out-dir /tmp/eval
```

## 5. Updates

```bash
git pull
dcp up -d --build          # migrations run automatically when the api starts (alembic upgrade head)
docker image prune -f
```

## 6. Backups and the nightly reset

All state lives in named volumes: `pg_data` (database), `app_data` (uploads, page images), `caddy_data`
(certificates), `hf_cache` (model, re-downloadable). `deploy/backup.sh` dumps the database and the uploaded files,
encrypts both with [age](https://age-encryption.org) and copies them off the server with [rclone](https://rclone.org).
`deploy/nightly.sh` runs it and then resets the public demo to its seed data (`NIGHTLY_RESET=false` keeps the data);
if the backup fails, nothing is reset.

1. On the server: `sudo apt install age rclone`, then `rclone config` to add a remote at another provider.
2. On **your** machine: `age-keygen -o mhc-backup.key`. Keep that file there, not on the server.
3. On the server, create `deploy/backup.env`:

   ```bash
   BACKUP_AGE_RECIPIENT=age1...        # the public key age-keygen printed
   BACKUP_REMOTE=offsite:mhc-backups   # the rclone remote and folder
   ```

4. Run `deploy/backup.sh` once by hand, then add the cron line (`crontab -e`):
   `15 2 * * * cd /srv/construction-agent-demo && deploy/nightly.sh >>nightly.log 2>&1`

Test a restore regularly (it uses a scratch database and leaves the live one alone). The private key is needed, so
copy a backup to a machine that has it, or bring the key to the server only for the test:

```bash
deploy/restore.sh --check backups/db-<stamp>.dump.age mhc-backup.key
deploy/restore.sh --yes   backups/db-<stamp>.dump.age mhc-backup.key backups/files-<stamp>.tgz.age   # overwrites
```

Uptime: set the repository variable `DEMO_URL` (`gh variable set DEMO_URL --body https://agent.example.com`);
`.github/workflows/uptime.yml` then checks `/api/healthz` every 15 minutes and GitHub emails you when it fails.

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
  identity-aware proxy or VPN before exposing real data) and rotating old backups on the remote.

## 9. Gate check after the first deploy

From another machine: TLS grade (`testssl.sh $DOMAIN`), open ports (`nmap -Pn $DOMAIN` shows 22, 80, 443 only) and
`docker run --rm -t ghcr.io/zaproxy/zaproxy:stable zap-baseline.py -t https://$DOMAIN`. Then, as a guest, try the
admin login, a salary question and another project's data: all must fail and appear in **Quản trị → Nhật ký** as
`access_denied` or `tool_denied`. Finish with `deploy/restore.sh --check`.
