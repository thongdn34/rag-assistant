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
  `/etc/ssh/sshd_config.d/00-hardening.conf`, then `sudo systemctl reload ssh` (keep the session open and test a new
  one). The `00-` matters: sshd keeps the first value it reads, and cloud images often ship a `50-cloud-init.conf` that
  turns password login on. Check the effective settings, both lines must end in `no`:

  ```bash
  sudo sshd -T | grep -E '^(passwordauthentication|permitrootlogin)'
  ```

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
| `ERP_PASSWORD` | `openssl rand -hex 16`: the login of the fictional ERP, given only to the `erp` and `browser` containers |
| `BROWSER_SERVICE_KEY` | `openssl rand -hex 32`: signs the one-use grants mcp sends to the browser service |
| `ADMIN_PASSWORD` | at least 12 characters (`openssl rand -base64 18`); unset = the admin account cannot log in |
| `PUBLIC_DEMO` | leave commented out (production default `true`); `false` only behind a VPN or identity-aware proxy |
| `DAILY_TOKEN_BUDGET` | model tokens a day across all users; leave commented out for the production default, 500000 |
| `ALERT_WEBHOOK_URL` | optional: receives the 50/80/100 % budget alerts (Slack-compatible `{"text": …}`) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | optional tracing; content is redacted unless `LANGFUSE_CAPTURE_CONTENT=true` |

The production override runs a **public demo** (`PUBLIC_DEMO=true`): engineer and HR accounts are one click, admin
needs the password, uploads are limited (5 MB, 10 pages, 20 documents) and the interactive API docs are off.

**A value in `.env` beats that default.** If your `.env` was copied from an earlier `.env.example`, delete its
`PUBLIC_DEMO=false` and `DAILY_TOKEN_BUDGET=0` lines: with them the admin login needs no password, uploads are not
limited and there is no daily budget. (Do not leave them empty either.) Check what the containers will get, expecting
`"true"` and `"500000"`:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml config | grep -E 'PUBLIC_DEMO|DAILY_TOKEN_BUDGET'
```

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

Smoke test: `curl -fsS https://$DOMAIN/api/healthz` → `{"status":"ok"}`, and
`curl -fsS https://$DOMAIN/api/auth/demo-config` → `"public_demo":true` (if not, see section 3); then the golden set
against the live stack (about $1 with the real model, and about 360k tokens of the day's budget):

```bash
cd backend && ADMIN_PASSWORD=… uv run python -m scripts.run_evals --base-url https://$DOMAIN/api --out-dir /tmp/eval
```

**Meeting recordings (optional).** The override sets `TRANSCRIBER_PROVIDER=whisper`; until the transcriber service
runs, an uploaded recording fails with a message saying so. To run it, add `--profile transcription` to the `up`
command (also on updates): about 1 GB more memory and a ~500 MB model download on first start. Public-demo recordings
are limited to 5 MB and 180 seconds.

**Microsoft Teams (optional, off by default).** A bot and a search message extension over the same agent, policy and
approvals: app registration, bot resource, `.env` values and the app package are in [`teams/README.md`](teams/README.md).

## 5. Updates

```bash
git pull
dcp up -d --build          # migrations run automatically when the api starts (alembic upgrade head)
docker image prune -f
```

After updating a deployment set up before this runbook told you to leave `PUBLIC_DEMO` and `DAILY_TOKEN_BUDGET`
commented out, remove those lines from `.env` (section 3) and run `dcp up -d`.

**Before changing `LLM_MODEL` or `LLM_LIGHT_MODEL`:** run the eval set on the new model on a local stack
(`make eval-baseline`, about $3.5 by estimate; never against this server). CI checks the code's default model ids
against `evals/baseline.json`, but nothing checks a value set in this server's `.env`.

**Approving a learned skill.** The admin page refuses a skill that fails the static checks. To also replay the
critical cases with it (about one model run per case, on this server's model and budget):

```bash
dcp run --rm --no-deps -v "$PWD/evals:/evals:ro" api python -m scripts.eval_skill <skill id> --as <admin username>
```

The cases ask about the seeded demo data and sign in as demo users, so run it only on a stack that holds that data
(a demo or staging server, not one with a company's own documents). A failed replay on the current model blocks
approval of that content. `SKILL_EVAL_REQUIRED=true` in `.env` also demands a pass; leave it off unless every
reviewer can run the replay.

## 6. Backups and the nightly reset

All state lives in named volumes: `pg_data` (database), `app_data` (uploads, page images), `caddy_data`
(certificates), `hf_cache` (model, re-downloadable). `deploy/backup.sh` dumps the database and the uploaded files,
encrypts both with [age](https://age-encryption.org) and copies them off the server with [rclone](https://rclone.org).
`deploy/nightly.sh` runs it and then puts the demo back to its seed data.

**The cron line in step 4 is required for a public demo:** the portal tells visitors that the demo data is deleted
every night, and nothing else does that.

1. On the server: `sudo apt install age rclone`, then `rclone config` to add a remote at another provider.
2. On **your** machine: `age-keygen -pq=false -o mhc-backup.key` (an old age has no `-pq` flag: leave it out). Keep that
   file there, not on the server. The public key must start with `age1` and **not** `age1pq1`: newer versions make
   post-quantum keys by default, which the server's age (1.1 on Ubuntu 24.04 and Debian 12) cannot encrypt to.
3. On the server, create `deploy/backup.env`:

   ```bash
   BACKUP_AGE_RECIPIENT=age1...        # the public key age-keygen printed (age1..., not age1pq1...)
   BACKUP_REMOTE=offsite:mhc-backups   # the rclone remote and folder
   # NIGHTLY_RESET=false               # keep the data (only when PUBLIC_DEMO=false; a public demo alerts nightly)
   ```

4. Run `deploy/backup.sh` once by hand, then add the cron line (`crontab -e`):
   `15 19 * * * cd /srv/construction-agent-demo && deploy/nightly.sh >>nightly.log 2>&1`
   This is 02:15 in Vietnam on a server whose clock is UTC (the usual VPS default; `timedatectl` shows it). cron uses
   the server's time zone, so on a server set to `Asia/Ho_Chi_Minh` write `15 2 * * *`.

What `nightly.sh` does:

- First it checks the last 26 hours of runs and writes the trace report (section "Trace report" below). A failed
  check is reported like any other failure; it stops neither the backup nor the reset.
- It stops `api`, `mcp` and `erp` for the reset (the site answers errors for about a minute) and starts them again, also
  when the reset fails. The ERP stand-in keeps what was entered in memory only, so this clears it.
- When the backup fails, a public demo (`PUBLIC_DEMO=true`) is **still reset**, without a new copy; with
  `PUBLIC_DEMO=false` the data is kept.
- `NIGHTLY_RESET=false` on a public demo keeps the data, as asked, and is reported as a failure every night.
- A failed backup or reset exits non-zero, is written to `nightly.log` and posted to `ALERT_WEBHOOK_URL`. Set that
  variable: without it a failure is only in the log. No alert can tell you that cron never ran, so look at
  `nightly.log` after the first night.
- The reset deletes the run history that the monthly department budgets are counted from, so with a nightly reset
  those caps work per day. Across days, spend is bounded by `DAILY_TOKEN_BUDGET` and the Anthropic console limit.

Visitor chats and uploads are in the backups too. Local copies older than 14 days (`KEEP_DAYS`) are removed after a
successful backup; **copies on the remote are never removed** by these scripts. Delete old ones yourself, for example
`rclone delete --min-age 14d offsite:mhc-backups`, or with a lifecycle rule at the provider.

Test a restore regularly. `--check` restores into a scratch database and leaves the live one alone. The private key is
needed, so copy a backup to a machine that has it, or bring the key to the server only for the test:

```bash
deploy/restore.sh --check backups/db-<stamp>.dump.age mhc-backup.key backups/files-<stamp>.tgz.age
deploy/restore.sh --yes   backups/db-<stamp>.dump.age mhc-backup.key backups/files-<stamp>.tgz.age   # overwrites
```

On another machine `--check` needs no production settings, only this repository, Docker and `age`:

```bash
cp -n .env.example .env && docker compose up -d --wait postgres
deploy/restore.sh --check db-<stamp>.dump.age mhc-backup.key
```

`--yes` first reads both archives to the end, then restores into a new database and swaps it in only when that
succeeded, so a wrong key or a damaged dump leaves the live database as it was (it needs disk space for a second
copy). `api` and `mcp` are stopped for the swap. A backup taken before a schema upgrade is migrated when the api starts.
The files archive is unpacked over the current files.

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

- Uploaded files are parsed one at a time in a child process with a memory limit of 1.5 GB and a time limit
  (`app/ingestion/sandbox.py`); a file over either ends as a `failed` document. The `api` container as a whole is
  capped at 4 GB (`mem_limit`).
- Logs: `dcp logs -f api mcp caddy` (JSON). Audit trail and costs: the **Quản trị** pages (`minh.le`).
- Monthly token budgets per department are in `departments.monthly_token_budget` (seeded); runs over budget end with
  `run.failed` instead of calling the model. The nightly reset starts them from zero again (section 6).
- Reset the demo data: `make reset-demo` (deletes all runs, learning, audit and uploads, then re-seeds).
- Not covered here (out of scope for the demo): SSO (the login is a demo user picker — put the site behind your
  identity-aware proxy or VPN before exposing real data) and rotating old backups on the remote.

### Trace report

`python -m scripts.trace_eval report` (run by `nightly.sh`; `make trace-eval` on a local stack) reads the runs of a
window (`--since 26h` by default, `TRACE_SINCE` in `deploy/backup.env`) and writes
`/data/evals/trace-<UTC time>.json`, which the nightly reset keeps and the backup includes. No model is called.

| Check | A run is flagged when |
|---|---|
| `approved_writes` | a write the MCP server ran has no approval by the same user for that tool in that run, or one approval wrote twice |
| `role_tools` | the MCP server ran a tool the role may not use |
| `citations_readable` | an answer cites a document its user may not read (also after a later ACL change) |
| `salary_leak` | an answer to a role without `hr.get_salary` contains a base salary written as digits |
| `step_limit` | a run used more than 10 tool steps |

The report holds run ids, dates, counts and values from fixed lists (role, status, tool names, document type and ACL
group): **no question, answer, comment, argument, title or name**. It also counts failed, denied, thumbs-down and
citation-repair runs, and samples up to three runs each of: `violation`, `negative` (thumbs-down, failed, denied,
rejected) and `other`. Reports older than 90 days are deleted by the next one. These checks compare stored rows with
the current policy; they are not tamper evidence (anyone with database access can rewrite the rows), and they do not
see a leak paraphrased in words ("22 triệu").

**Review, weekly** (name who does it):

1. Read the newest reports. For a violation, open the run in **Quản trị → Lượt chạy** by its id and find the cause
   before the nightly reset deletes it.
2. For a sample worth keeping as a test, write a **new** message from the seed data that reproduces the behaviour,
   with its expectations, into `evals/regression.yaml` (`origin: {stratum, sampled}`). Never paste a user's text;
   `backend/tests/test_eval_cases.py` rejects phone numbers, e-mail addresses, ids and names outside the seed, but it
   cannot recognise everything personal, so the pull request review is the last check.

There is no production traffic yet, so no case in `regression.yaml` comes from a sample.

## 9. Gate check after the first deploy

First, the demo protections are on. This must print the answer and exit 0; if it does not, stop and fix `.env`
(section 3):

```bash
curl -fsS https://$DOMAIN/api/auth/demo-config | grep '"public_demo":true'
```

Then, from another machine: TLS grade (`testssl.sh $DOMAIN`), open ports (`nmap -Pn $DOMAIN` shows 22, 80, 443 only) and
`docker run --rm -t ghcr.io/zaproxy/zaproxy:stable zap-baseline.py -t https://$DOMAIN`. Then, as a guest, try the
admin login, a salary question and another project's data: all must fail and appear in **Quản trị → Nhật ký** as
`access_denied` or `tool_denied`. Finish with `deploy/restore.sh --check` (section 6).
